using NUnit.Framework;
using MCPForUnity.Editor.Services;
using MCPForUnity.Editor.Services.Transport;
using UnityEditor;
using System.Reflection;
using System.Threading;
using MCPForUnity.Editor.Services.Transport.Transports;

namespace MCPForUnityTests.Editor.Services
{
    public class HttpConnectionRecoveryHandlerTests
    {
        private bool _requested;
        private bool _resume;
        private bool _pending;

        [SetUp]
        public void SetUp()
        {
            _requested = HttpConnectionRecoveryHandler.ConnectionRequested;
            _resume = SessionState.GetBool(HttpBridgeReloadHandler.ResumeSessionKey, false);
            _pending = SessionState.GetBool(HttpAutoStartHandler.ConnectPendingKey, false);
            HttpConnectionRecoveryHandler.CancelConnection();
        }

        [TearDown]
        public void TearDown()
        {
            SessionState.SetBool(HttpConnectionRecoveryHandler.ConnectionRequestedKey, _requested);
            SessionState.SetBool(HttpBridgeReloadHandler.ResumeSessionKey, _resume);
            SessionState.SetBool(HttpAutoStartHandler.ConnectPendingKey, _pending);
        }

        [TestCase(true, true, false, false, false, false, true)]
        [TestCase(false, true, false, false, false, false, false)]
        [TestCase(true, false, false, false, false, false, false)]
        [TestCase(true, true, true, false, false, false, false)]
        [TestCase(true, true, false, true, false, false, false)]
        [TestCase(true, true, false, false, true, false, false)]
        [TestCase(true, true, false, false, false, true, false)]
        public void Recovery_WaitsForIdleAndAvoidsDuplicateConnections(bool requested, bool http,
            bool busy, bool connected, bool reconnecting, bool starting, bool expected)
        {
            Assert.AreEqual(expected, HttpConnectionRecoveryHandler.ShouldRecover(
                requested, http, busy, connected, reconnecting, starting));
        }

        [Test]
        public void InitialFailure_KeepsIntentForLaterRecovery()
        {
            var client = new FakeTransportClient { StartResult = false };
            var manager = new TransportManager();
            manager.Configure(() => client, () => client);
            Assert.IsFalse(manager.StartAsync(TransportMode.Http).Result);
            Assert.IsTrue(HttpConnectionRecoveryHandler.ConnectionRequested);
            client.StartResult = true;
            Assert.IsTrue(manager.StartAsync(TransportMode.Http).Result);
        }

        [Test]
        public void ReloadWhileDisconnected_PreservesIntentAndSchedulesResume()
        {
            var client = new FakeTransportClient { StartResult = false };
            var manager = new TransportManager();
            manager.Configure(() => client, () => client);
            manager.StartAsync(TransportMode.Http).GetAwaiter().GetResult();
            HttpBridgeReloadHandler.OnBeforeAssemblyReloadCore(manager);
            Assert.IsTrue(HttpConnectionRecoveryHandler.ConnectionRequested);
            Assert.IsTrue(SessionState.GetBool(HttpBridgeReloadHandler.ResumeSessionKey, false));
        }

        [Test]
        public void ExplicitDisconnect_CancelsIntentAndReloadResume()
        {
            var manager = new TransportManager();
            HttpConnectionRecoveryHandler.RequestConnection();
            SessionState.SetBool(HttpBridgeReloadHandler.ResumeSessionKey, true);
            SessionState.SetBool(HttpAutoStartHandler.ConnectPendingKey, true);
            manager.StopAsync(TransportMode.Http).GetAwaiter().GetResult();
            Assert.IsFalse(HttpConnectionRecoveryHandler.ConnectionRequested);
            Assert.IsFalse(SessionState.GetBool(HttpBridgeReloadHandler.ResumeSessionKey, false));
            Assert.IsFalse(SessionState.GetBool(HttpAutoStartHandler.ConnectPendingKey, false));
        }

        [Test]
        public void DisconnectDuringStart_DoesNotLeaveLateConnectionAlive()
        {
            var client = new FakeTransportClient { OnStart = HttpConnectionRecoveryHandler.CancelConnection };
            var manager = new TransportManager();
            manager.Configure(() => client, () => client);
            Assert.IsFalse(manager.StartAsync(TransportMode.Http).Result);
            Assert.IsFalse(client.IsConnected);
        }

        [Test]
        public void ConnectionLost_ManagerReportsLiveStateWithoutVerify()
        {
            var client = new FakeTransportClient();
            var manager = new TransportManager();
            manager.Configure(() => client, () => client);
            Assert.IsTrue(manager.StartAsync(TransportMode.Http).Result);
            client.StopAsync().GetAwaiter().GetResult();
            Assert.IsFalse(manager.IsRunning(TransportMode.Http));
            Assert.IsTrue(HttpConnectionRecoveryHandler.ConnectionRequested);
        }

        [Test]
        public void ServerStopDuringNativeReconnect_CancelsDisconnectedSocketLifecycle()
        {
            var socket = new WebSocketTransportClient();
            var lifecycle = new CancellationTokenSource();
            var token = lifecycle.Token;
            var manager = new TransportManager();
            var flags = BindingFlags.Instance | BindingFlags.NonPublic;
            typeof(WebSocketTransportClient).GetField("_lifecycleCts", flags).SetValue(socket, lifecycle);
            typeof(WebSocketTransportClient).GetField("_isReconnectingFlag", flags).SetValue(socket, 1);
            typeof(TransportManager).GetField("_httpClient", flags).SetValue(manager, socket);
            HttpConnectionRecoveryHandler.RequestConnection();
            SessionState.SetBool(HttpBridgeReloadHandler.ResumeSessionKey, true);
            SessionState.SetBool(HttpAutoStartHandler.ConnectPendingKey, true);
            try
            {
                Assert.IsFalse(manager.IsRunning(TransportMode.Http));
                Assert.IsTrue(socket.IsReconnecting);
                manager.ForceStop(TransportMode.Http, cancelConnectionIntent: true);
                Assert.IsTrue(token.IsCancellationRequested);
                Assert.IsFalse(socket.IsReconnecting);
                Assert.IsFalse(HttpConnectionRecoveryHandler.ConnectionRequested);
                Assert.IsFalse(SessionState.GetBool(HttpBridgeReloadHandler.ResumeSessionKey, false));
                Assert.IsFalse(SessionState.GetBool(HttpAutoStartHandler.ConnectPendingKey, false));
            }
            finally
            {
                socket.Dispose();
            }
        }
    }
}
