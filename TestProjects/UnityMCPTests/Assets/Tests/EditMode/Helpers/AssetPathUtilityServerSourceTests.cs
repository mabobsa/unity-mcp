using MCPForUnity.Editor.Constants;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Services;
using MCPForUnity.Editor.Services.Server;
using NUnit.Framework;
using UnityEditor;

namespace MCPForUnityTests.Editor.Helpers
{
    public class AssetPathUtilityServerSourceTests : TransportPreferenceTestBase
    {
        private static readonly string[] Keys = { EditorPrefKeys.GitUrlOverride, EditorPrefKeys.HttpBaseUrl };
        private readonly string[] _saved = new string[Keys.Length];

        [SetUp]
        public void SetUp()
        {
            for (int i = 0; i < Keys.Length; i++)
            {
                _saved[i] = EditorPrefs.HasKey(Keys[i]) ? EditorPrefs.GetString(Keys[i]) : null;
                EditorPrefs.DeleteKey(Keys[i]);
            }
        }

        [TearDown]
        public void TearDown()
        {
            for (int i = 0; i < Keys.Length; i++)
            {
                if (_saved[i] == null) EditorPrefs.DeleteKey(Keys[i]);
                else EditorPrefs.SetString(Keys[i], _saved[i]);
            }
        }

        [Test]
        public void WithoutOverride_UsesForkServerPinnedToFullCommit()
        {
            string source = AssetPathUtility.GetMcpServerPackageSource();

            StringAssert.IsMatch(@"^git\+https://github\.com/mabobsa/unity-mcp@[0-9a-f]{40}#subdirectory=Server$", source);
            CollectionAssert.AreEqual(new[] { "--from", source }, AssetPathUtility.GetBetaServerFromArgsList());
            // A local source would add --no-cache --refresh and clone the repository on every start.
            Assert.IsFalse(AssetPathUtility.IsLocalServerPath());
        }

        [Test]
        public void Override_TakesPrecedenceOverForkServer()
        {
            const string source = "mcpforunityserver==10.3.0";
            EditorPrefs.SetString(EditorPrefKeys.GitUrlOverride, source);

            Assert.AreEqual(source, AssetPathUtility.GetMcpServerPackageSource());
            CollectionAssert.AreEqual(new[] { "--from", source }, AssetPathUtility.GetBetaServerFromArgsList());
        }

        [Test]
        public void HttpServerCommand_QuotesForkServerSource()
        {
            EditorPrefs.SetBool(EditorPrefKeys.UseHttpTransport, true);
            EditorPrefs.SetString(EditorPrefKeys.HttpBaseUrl, "http://127.0.0.1:18081");
            EditorConfigurationCache.Instance.Refresh();

            Assert.IsTrue(new ServerCommandBuilder().TryBuildCommand(out _, out string arguments, out string display, out string error), error);
            TestContext.WriteLine(display);
            StringAssert.Contains($"--from \"{AssetPathUtility.DefaultServerSource}\" mcp-for-unity --transport http --http-url http://127.0.0.1:18081", arguments);
        }
    }
}
