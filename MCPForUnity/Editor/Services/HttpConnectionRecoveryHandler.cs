using System;
using System.Threading.Tasks;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Services.Transport;
using MCPForUnity.Editor.Services.Transport.Transports;
using UnityEditor;
using UnityEngine;

namespace MCPForUnity.Editor.Services
{
    [InitializeOnLoad]
    internal static class HttpConnectionRecoveryHandler
    {
        internal const string ConnectionRequestedKey = "MCPForUnity.HttpConnectionRequested";
        private static Task _attempt;
        private static double _nextCheck;
        private static bool _quitting;

        /// <summary>True only while a recovery attempt is being dispatched.</summary>
        internal static bool IsRecovering { get; private set; }

        /// <summary>
        /// Counts session starts other than recovery attempts, so a slow server stop can tell
        /// that a different session was requested while it waited.
        /// </summary>
        internal static int SessionRequest { get; private set; }

        static HttpConnectionRecoveryHandler()
        {
            if (Application.isBatchMode &&
                string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("UNITY_MCP_ALLOW_BATCH"))) return;
            EditorApplication.update += Tick;
            EditorApplication.quitting += () => _quitting = true;
        }

        internal static bool ConnectionRequested => SessionState.GetBool(ConnectionRequestedKey, false);

        internal static void RequestConnection()
        {
            if (!IsRecovering) SessionRequest++;
            SessionState.SetBool(ConnectionRequestedKey, true);
        }

        internal static void CancelConnection()
        {
            SessionState.EraseBool(ConnectionRequestedKey);
            HttpBridgeReloadHandler.CancelPendingResume();
            HttpAutoStartHandler.CancelPendingReconnect();
        }

        internal static bool ShouldRecover(bool requested, bool useHttp, bool editorBusy,
            bool connected, bool reconnecting, bool starting) =>
            requested && useHttp && !editorBusy && !connected && !reconnecting && !starting;

        private static void Tick()
        {
            if (_quitting || EditorApplication.timeSinceStartup < _nextCheck) return;
            _nextCheck = EditorApplication.timeSinceStartup + 10;
            try
            {
                var manager = MCPServiceLocator.TransportManager;
                var socket = manager.GetClient(TransportMode.Http) as WebSocketTransportClient;
                bool starting = (_attempt != null && !_attempt.IsCompleted)
                    || manager.IsStarting(TransportMode.Http)
                    || HttpBridgeReloadHandler.IsResumePending
                    || SessionState.GetBool(HttpAutoStartHandler.ConnectPendingKey, false);
                if (!ShouldRecover(ConnectionRequested, EditorConfigurationCache.Instance.UseHttpTransport,
                    HttpBridgeReloadHandler.IsEditorBusy(), manager.IsRunning(TransportMode.Http),
                    socket?.IsReconnecting ?? false, starting)) return;
                _attempt = RecoverAsync(manager);
            }
            catch (Exception ex)
            {
                McpLog.Debug($"[HTTP Recovery] Waiting for editor services: {ex.Message}");
            }
        }

        private static async Task RecoverAsync(TransportManager manager)
        {
            try
            {
                // Connection only. A single external watchdog owns server restarts.
                Task<bool> start;
                IsRecovering = true;
                try { start = manager.StartAsync(TransportMode.Http); }
                finally { IsRecovering = false; }
                if (await start)
                    McpLog.Info("[HTTP Recovery] Session reconnected", false);
            }
            catch (Exception ex)
            {
                McpLog.Debug($"[HTTP Recovery] Connection attempt failed: {ex.Message}");
            }
        }
    }
}
