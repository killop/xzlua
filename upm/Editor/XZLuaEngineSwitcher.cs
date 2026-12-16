#if UNITY_2022_3_OR_NEWER && !XLUA_GENERAL
using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEditor.PackageManager;
using UnityEngine;

namespace CSObjectWrapEditor
{
    public enum XZLuaSwitchStatus
    {
        Applied,
        AlreadyActive,
        PendingEditorRestart,
        ReadOnlyPackage,
        InvalidEngine,
        IntegrityError
    }

    public readonly struct XZLuaSwitchResult
    {
        public readonly XZLuaSwitchStatus Status;
        public readonly string Message;
        public readonly string EngineId;

        public XZLuaSwitchResult(XZLuaSwitchStatus status, string engineId, string message)
        {
            Status = status;
            EngineId = engineId;
            Message = message;
        }
    }

    [InitializeOnLoad]
    public static class XZLuaEngineSwitcher
    {
        public const string PackageName = "com.funplus.xzlua";
        const string PluginsCacheDir = "Plugins~";
        const string RuntimePluginsRel = "Runtime/Plugins";

        static XZLuaEngineManifest cachedManifest;
        static string cachedManifestRoot;

        static XZLuaEngineSwitcher()
        {
            EditorApplication.delayCall += SyncOnEditorLoad;
        }

        static void SyncOnEditorLoad()
        {
            if (Application.isPlaying) return;
            var settings = XZLuaProjectSettings.Load();
            if (!settings.autoSyncOnLoad && !settings.pendingEditorRestart) return;
            var manifest = LoadManifest();
            if (manifest == null) return;
            string desired = string.IsNullOrEmpty(settings.engine) ? manifest.defaultEngine : settings.engine;
            string installed = DetectInstalledEngine(manifest);
            if (string.Equals(installed, desired, StringComparison.OrdinalIgnoreCase))
            {
                if (settings.pendingEditorRestart || settings.lastAppliedEngine != desired)
                {
                    settings.pendingEditorRestart = false;
                    settings.lastAppliedEngine = desired;
                    settings.Save();
                }
                return;
            }
            if (!IsPackageWritable()) return;
            var result = ApplyEngine(desired, saveSettings: true, allowRefresh: true);
            if (result.Status == XZLuaSwitchStatus.Applied)
                Debug.Log("[XZLua] Auto-synced native engine to " + desired + " from " + XZLuaProjectSettings.RelativePath);
            else if (result.Status == XZLuaSwitchStatus.PendingEditorRestart)
                Debug.LogWarning("[XZLua] " + result.Message);
        }

        public static UnityEditor.PackageManager.PackageInfo GetPackageInfo()
        {
            return UnityEditor.PackageManager.PackageInfo.FindForAssembly(typeof(XZLuaEngineSwitcher).Assembly);
        }

        public static string GetPackageRoot()
        {
            var info = GetPackageInfo();
            if (info != null && !string.IsNullOrEmpty(info.resolvedPath))
                return info.resolvedPath;
            return null;
        }

        public static bool IsPackageWritable()
        {
            var info = GetPackageInfo();
            if (info == null) return false;
            return info.source == PackageSource.Local || info.source == PackageSource.Embedded;
        }

        public static string GetPackageSourceLabel()
        {
            var info = GetPackageInfo();
            return info != null ? info.source.ToString() : "Unknown";
        }

        public static XZLuaEngineManifest LoadManifest(bool forceReload = false)
        {
            string root = GetPackageRoot();
            if (string.IsNullOrEmpty(root)) return null;
            if (!forceReload && cachedManifest != null && string.Equals(cachedManifestRoot, root, StringComparison.OrdinalIgnoreCase))
                return cachedManifest;
            string path = Path.Combine(root, PluginsCacheDir, "manifest.json");
            if (!File.Exists(path)) return null;
            try
            {
                cachedManifest = JsonUtility.FromJson<XZLuaEngineManifest>(File.ReadAllText(path, Encoding.UTF8));
                cachedManifestRoot = root;
                return cachedManifest;
            }
            catch (Exception ex)
            {
                Debug.LogError("[XZLua] Failed to parse Plugins~/manifest.json: " + ex.Message);
                return null;
            }
        }

        public static string Sha256File(string path)
        {
            using (var sha = SHA256.Create())
            using (var stream = File.OpenRead(path))
            {
                byte[] hash = sha.ComputeHash(stream);
                var sb = new StringBuilder(hash.Length * 2);
                for (int i = 0; i < hash.Length; ++i)
                    sb.Append(hash[i].ToString("x2"));
                return sb.ToString();
            }
        }

        public static string Sha256Entry(string path)
        {
            if (Directory.Exists(path))
            {
                // Matches Python upm.digest(upm.manifest(dir)): compact sorted JSON of relpath -> sha256.
                var files = Directory.GetFiles(path, "*", SearchOption.AllDirectories);
                var entries = new List<KeyValuePair<string, string>>(files.Length);
                foreach (var f in files)
                {
                    string rel = f.Substring(path.Length + 1).Replace('\\', '/');
                    entries.Add(new KeyValuePair<string, string>(rel, Sha256File(f)));
                }
                entries.Sort((a, b) => string.CompareOrdinal(a.Key, b.Key));
                var sb = new StringBuilder("{");
                for (int i = 0; i < entries.Count; ++i)
                {
                    if (i > 0) sb.Append(',');
                    sb.Append('"').Append(entries[i].Key).Append("\":\"").Append(entries[i].Value).Append('"');
                }
                sb.Append('}');
                using (var sha = SHA256.Create())
                {
                    byte[] h = sha.ComputeHash(Encoding.UTF8.GetBytes(sb.ToString()));
                    var hex = new StringBuilder(h.Length * 2);
                    for (int i = 0; i < h.Length; ++i) hex.Append(h[i].ToString("x2"));
                    return hex.ToString();
                }
            }
            return Sha256File(path);
        }

        static bool EntryExists(string path) => File.Exists(path) || Directory.Exists(path);

        static void CopyEntry(string src, string dst)
        {
            if (Directory.Exists(src))
            {
                if (Directory.Exists(dst)) Directory.Delete(dst, true);
                foreach (var dir in Directory.GetDirectories(src, "*", SearchOption.AllDirectories))
                    Directory.CreateDirectory(dir.Replace(src, dst));
                Directory.CreateDirectory(dst);
                foreach (var f in Directory.GetFiles(src, "*", SearchOption.AllDirectories))
                    File.Copy(f, f.Replace(src, dst), overwrite: true);
                return;
            }
            Directory.CreateDirectory(Path.GetDirectoryName(dst));
            File.Copy(src, dst, overwrite: true);
        }

        public static string DetectInstalledEngine(XZLuaEngineManifest manifest = null)
        {
            manifest = manifest ?? LoadManifest();
            string root = GetPackageRoot();
            if (manifest == null || manifest.engines == null || string.IsNullOrEmpty(root))
                return "Unknown";

            string runtimePlugins = Path.Combine(root, RuntimePluginsRel);
            var allKnownPaths = CollectAllKnownPluginPaths(manifest);
            for (int i = 0; i < manifest.engines.Length; ++i)
            {
                var entry = manifest.engines[i];
                if (entry.files == null || entry.files.Length == 0) continue;
                var ownPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                bool allMatch = true;
                for (int j = 0; j < entry.files.Length; ++j)
                {
                    var pf = entry.files[j];
                    ownPaths.Add(pf.path);
                    string dst = Path.Combine(runtimePlugins, pf.path.Replace('/', Path.DirectorySeparatorChar));
                    if (!EntryExists(dst) || !string.Equals(Sha256Entry(dst), pf.sha256, StringComparison.OrdinalIgnoreCase))
                    {
                        allMatch = false;
                        break;
                    }
                }
                if (allMatch)
                {
                    foreach (var known in allKnownPaths)
                    {
                        if (ownPaths.Contains(known)) continue;
                        string extra = Path.Combine(runtimePlugins, known.Replace('/', Path.DirectorySeparatorChar));
                        if (EntryExists(extra)) { allMatch = false; break; }
                    }
                }
                if (allMatch) return entry.id;
            }
            return "Modified/Mismatch";
        }

        static HashSet<string> CollectAllKnownPluginPaths(XZLuaEngineManifest manifest)
        {
            var set = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (manifest == null || manifest.engines == null) return set;
            foreach (var e in manifest.engines)
            {
                if (e.files == null) continue;
                foreach (var pf in e.files) set.Add(pf.path);
            }
            return set;
        }

        static void RestoreCachedMetaIfMissing(string packageRoot, string relPath, string activeDst)
        {
            string metaDst = activeDst + ".meta";
            if (File.Exists(metaDst)) return;
            string metaSrc = Path.Combine(packageRoot, PluginsCacheDir, "meta", relPath.Replace('/', Path.DirectorySeparatorChar) + ".meta.tpl");
            if (File.Exists(metaSrc))
                File.Copy(metaSrc, metaDst, overwrite: false);
        }

        static void RemoveEntryAndMeta(string path)
        {
            if (Directory.Exists(path)) Directory.Delete(path, true);
            else if (File.Exists(path)) File.Delete(path);
            string meta = path + ".meta";
            if (File.Exists(meta)) File.Delete(meta);
        }

        public static bool IsWxRestrictedTarget(BuildTarget target)
        {
            switch (target)
            {
                case BuildTarget.iOS:
                case BuildTarget.tvOS:
                case BuildTarget.PS5:
                case BuildTarget.PS4:
                case BuildTarget.Switch:
                case BuildTarget.WebGL:
                    return true;
                default:
                    return false;
            }
        }

        public static string ValidateBuildTarget(string engineId, BuildTarget target)
        {
            if (string.Equals(engineId, "E2", StringComparison.OrdinalIgnoreCase) && IsWxRestrictedTarget(target))
            {
                return "XZLua engine E2 (ZLuaVM JIT) is prohibited on " + target +
                       " due to platform W^X restrictions. Switch to E1 (ZLuaVM AOT) or D+ (Bridge) in Project Settings -> XZLua.";
            }
            return null;
        }

        public static List<string> VerifyEngineChecksums(string engineId)
        {
            var issues = new List<string>();
            var manifest = LoadManifest(forceReload: true);
            string root = GetPackageRoot();
            if (manifest == null || string.IsNullOrEmpty(root))
            {
                issues.Add("Cannot locate com.funplus.xzlua package manifest.");
                return issues;
            }
            var entry = manifest.Find(engineId);
            if (entry == null)
            {
                issues.Add("Unknown engine: " + engineId);
                return issues;
            }
            string cacheRoot = Path.Combine(root, PluginsCacheDir, entry.tag);
            string activeRoot = Path.Combine(root, RuntimePluginsRel);
            if (entry.files == null || entry.files.Length == 0)
            {
                issues.Add("Manifest contains no plugin files for " + entry.id);
                return issues;
            }
            foreach (var pf in entry.files)
            {
                string relOs = pf.path.Replace('/', Path.DirectorySeparatorChar);
                string src = Path.Combine(cacheRoot, relOs);
                if (!EntryExists(src))
                {
                    issues.Add("Missing cached binary: Plugins~/" + entry.tag + "/" + pf.path);
                    continue;
                }
                string srcHash = Sha256Entry(src);
                if (!string.Equals(srcHash, pf.sha256, StringComparison.OrdinalIgnoreCase))
                    issues.Add("Checksum mismatch in Plugins~/" + entry.tag + "/" + pf.path);

                string dst = Path.Combine(activeRoot, relOs);
                if (!EntryExists(dst))
                    issues.Add("Missing active binary: Runtime/Plugins/" + pf.path);
                else if (!string.Equals(Sha256Entry(dst), pf.sha256, StringComparison.OrdinalIgnoreCase))
                    issues.Add("Active binary differs from " + entry.id + ": Runtime/Plugins/" + pf.path);
            }
            return issues;
        }

        public static XZLuaSwitchResult ApplyEngine(string engineId, bool saveSettings = true, bool allowRefresh = true)
        {
            var manifest = LoadManifest(forceReload: true);
            string root = GetPackageRoot();
            if (manifest == null || string.IsNullOrEmpty(root))
                return new XZLuaSwitchResult(XZLuaSwitchStatus.IntegrityError, engineId, "Cannot locate Plugins~/manifest.json in com.funplus.xzlua.");

            var entry = manifest.Find(engineId);
            if (entry == null)
                return new XZLuaSwitchResult(XZLuaSwitchStatus.InvalidEngine, engineId, "Unsupported XZLua engine '" + engineId + "'. Expected D+, E1, or E2.");

            var settings = XZLuaProjectSettings.Load();
            string installed = DetectInstalledEngine(manifest);
            if (string.Equals(installed, entry.id, StringComparison.OrdinalIgnoreCase))
            {
                if (saveSettings)
                {
                    settings.engine = entry.id;
                    settings.lastAppliedEngine = entry.id;
                    settings.pendingEditorRestart = false;
                    settings.Save();
                }
                return new XZLuaSwitchResult(XZLuaSwitchStatus.AlreadyActive, entry.id, "Engine " + entry.id + " is already active.");
            }

            if (!IsPackageWritable())
            {
                return new XZLuaSwitchResult(
                    XZLuaSwitchStatus.ReadOnlyPackage,
                    entry.id,
                    "Package com.funplus.xzlua is installed read-only (" + GetPackageSourceLabel() +
                    "). Use 'Embed Package' in Project Settings -> XZLua (or install as a local file: package) to switch engines.");
            }

            string cacheRoot = Path.Combine(root, PluginsCacheDir, entry.tag);
            string activeRoot = Path.Combine(root, RuntimePluginsRel);

            // Validate every source binary before mutating Runtime/Plugins.
            for (int i = 0; i < entry.files.Length; ++i)
            {
                var pf = entry.files[i];
                string src = Path.Combine(cacheRoot, pf.path.Replace('/', Path.DirectorySeparatorChar));
                if (!EntryExists(src))
                    return new XZLuaSwitchResult(XZLuaSwitchStatus.IntegrityError, entry.id, "Missing binary: Plugins~/" + entry.tag + "/" + pf.path);
                if (!string.Equals(Sha256Entry(src), pf.sha256, StringComparison.OrdinalIgnoreCase))
                    return new XZLuaSwitchResult(XZLuaSwitchStatus.IntegrityError, entry.id, "Corrupted binary checksum: Plugins~/" + entry.tag + "/" + pf.path);
            }

            var lockedFiles = new List<string>();
            int copied = 0;
            var ownPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            for (int i = 0; i < entry.files.Length; ++i)
            {
                var pf = entry.files[i];
                ownPaths.Add(pf.path);
                string relOs = pf.path.Replace('/', Path.DirectorySeparatorChar);
                string src = Path.Combine(cacheRoot, relOs);
                string dst = Path.Combine(activeRoot, relOs);
                RestoreCachedMetaIfMissing(root, pf.path, dst);
                if (EntryExists(dst) && string.Equals(Sha256Entry(dst), pf.sha256, StringComparison.OrdinalIgnoreCase))
                    continue;
                try
                {
                    CopyEntry(src, dst);
                    RestoreCachedMetaIfMissing(root, pf.path, dst);
                    ++copied;
                }
                catch (IOException)
                {
                    lockedFiles.Add(pf.path);
                }
                catch (UnauthorizedAccessException)
                {
                    lockedFiles.Add(pf.path);
                }
            }

            // Remove plugins that belong only to other engines (e.g. iOS/libxlua.a when switching to E2).
            foreach (var known in CollectAllKnownPluginPaths(manifest))
            {
                if (ownPaths.Contains(known)) continue;
                string extra = Path.Combine(activeRoot, known.Replace('/', Path.DirectorySeparatorChar));
                if (!EntryExists(extra)) continue;
                try
                {
                    RemoveEntryAndMeta(extra);
                    ++copied;
                }
                catch (IOException) { lockedFiles.Add(known); }
                catch (UnauthorizedAccessException) { lockedFiles.Add(known); }
            }

            if (saveSettings)
            {
                settings.engine = entry.id;
                settings.pendingEditorRestart = lockedFiles.Count > 0;
                if (lockedFiles.Count == 0)
                    settings.lastAppliedEngine = entry.id;
                settings.Save();
            }

            if (allowRefresh && copied > 0)
                AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport);

            if (lockedFiles.Count > 0)
            {
                return new XZLuaSwitchResult(
                    XZLuaSwitchStatus.PendingEditorRestart,
                    entry.id,
                    "Saved target engine " + entry.id + ", but currently loaded plugin(s) could not be overwritten while Unity Editor holds them open: " +
                    string.Join(", ", lockedFiles) + ". Restart Unity Editor to finish switching automatically.");
            }

            return new XZLuaSwitchResult(
                XZLuaSwitchStatus.Applied,
                entry.id,
                "Switched XZLua engine to " + entry.displayName + " (" + copied + " plugin file(s) updated).");
        }

        public static void EmbedPackage()
        {
            Debug.Log("[XZLua] Embedding package " + PackageName + " into Packages/" + PackageName + "...");
            Client.Embed(PackageName);
        }

        /// <summary>
        /// Batch-mode / CI entrypoint: set env var XZ_ENGINE=D+|E1|E2 and invoke
        /// -executeMethod CSObjectWrapEditor.XZLuaEngineSwitcher.SwitchEngineFromCommandLine
        /// </summary>
        public static void SwitchEngineFromCommandLine()
        {
            string target = Environment.GetEnvironmentVariable("XZ_ENGINE");
            if (string.IsNullOrEmpty(target))
                throw new InvalidOperationException("XZ_ENGINE environment variable is required (D+, E1, or E2).");
            var res = ApplyEngine(target, saveSettings: true, allowRefresh: true);
            Debug.Log("XZSWITCH|" + res.Status + "|" + res.EngineId + "|" + res.Message);
            if (res.Status != XZLuaSwitchStatus.Applied && res.Status != XZLuaSwitchStatus.AlreadyActive)
                throw new InvalidOperationException("XZLua engine switch failed: " + res.Status + " - " + res.Message);
        }
    }

    internal sealed class XZLuaEngineBuildGuard : IPreprocessBuildWithReport
    {
        // Run before PlayerBindings (callbackOrder = 0) so plugins match before IL2CPP build starts.
        public int callbackOrder => -200;

        public void OnPreprocessBuild(BuildReport report)
        {
            var manifest = XZLuaEngineSwitcher.LoadManifest(forceReload: true);
            if (manifest == null) return;

            var settings = XZLuaProjectSettings.Load();
            string desired = string.IsNullOrEmpty(settings.engine) ? manifest.defaultEngine : settings.engine;

            if (settings.enforceWxGuard)
            {
                string wxError = XZLuaEngineSwitcher.ValidateBuildTarget(desired, report.summary.platform);
                if (!string.IsNullOrEmpty(wxError))
                    throw new BuildFailedException(wxError);
            }

            string installed = XZLuaEngineSwitcher.DetectInstalledEngine(manifest);
            if (!string.Equals(installed, desired, StringComparison.OrdinalIgnoreCase))
            {
                var res = XZLuaEngineSwitcher.ApplyEngine(desired, saveSettings: true, allowRefresh: true);
                if (res.Status != XZLuaSwitchStatus.Applied && res.Status != XZLuaSwitchStatus.AlreadyActive)
                    throw new BuildFailedException("[XZLua] Active plugins (" + installed + ") do not match configured engine (" + desired + "): " + res.Message);
            }

            var issues = XZLuaEngineSwitcher.VerifyEngineChecksums(desired);
            if (issues.Count > 0)
                throw new BuildFailedException("[XZLua] Plugin checksum verification failed for " + desired + ":\n" + string.Join("\n", issues));

            Debug.Log("[XZLua] Build verified engine=" + desired + " target=" + report.summary.platform + " package=" + manifest.packageVersion);
        }
    }
}
#endif
