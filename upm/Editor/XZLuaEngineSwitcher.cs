#if UNITY_2022_3_OR_NEWER && !XLUA_GENERAL
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using UnityEditor;
using UnityEditor.Build;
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
        PermissionError,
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
            var entry = manifest.Find(desired);
            if (entry != null) desired = entry.id;
            string installed = DetectInstalledEngine(manifest);
            if (string.Equals(installed, desired, StringComparison.OrdinalIgnoreCase))
            {
                if (settings.pendingEditorRestart || !string.Equals(settings.lastAppliedEngine, desired, StringComparison.OrdinalIgnoreCase))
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
            else if (result.Status == XZLuaSwitchStatus.PendingEditorRestart || result.Status == XZLuaSwitchStatus.PermissionError)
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

        // Strict path containment & symlink/junction rejection for all plugin I/O.
        static string NormalizeDir(string dir) =>
            Path.GetFullPath(dir).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);

        static bool HasReparsePointInTree(string rootNorm, string targetFull)
        {
            string cur = targetFull;
            while (!string.IsNullOrEmpty(cur) && cur.Length >= rootNorm.Length)
            {
                if (File.Exists(cur) || Directory.Exists(cur))
                {
                    if ((File.GetAttributes(cur) & FileAttributes.ReparsePoint) != 0)
                        return true;
                }
                if (string.Equals(cur, rootNorm, StringComparison.OrdinalIgnoreCase))
                    break;
                cur = Path.GetDirectoryName(cur);
            }
            return false;
        }

        static string ResolveSafeSubPath(string rootDir, string relPath)
        {
            if (string.IsNullOrWhiteSpace(rootDir) || string.IsNullOrWhiteSpace(relPath))
                throw new InvalidOperationException("Empty plugin path.");
            string relNorm = relPath.Replace('\\', '/');
            if (Path.IsPathRooted(relPath) || relNorm.StartsWith("/", StringComparison.Ordinal) ||
                relNorm.Contains(":"))
                throw new InvalidOperationException("Absolute plugin path is forbidden: " + relPath);
            var segments = relNorm.Split('/');
            for (int i = 0; i < segments.Length; ++i)
            {
                if (segments[i] == ".." || segments[i] == ".")
                    throw new InvalidOperationException("Relative traversal in plugin path is forbidden: " + relPath);
            }
            string rootNorm = NormalizeDir(rootDir);
            string combined = Path.GetFullPath(Path.Combine(rootNorm, relNorm.Replace('/', Path.DirectorySeparatorChar)));
            string prefix = rootNorm + Path.DirectorySeparatorChar;
            if (!combined.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Plugin path escapes package root: " + relPath);
            if (HasReparsePointInTree(rootNorm, combined))
                throw new InvalidOperationException("Refusing to traverse symlink/junction in plugin path: " + relPath);
            return combined;
        }

        static bool IsIgnoredMetadataFile(string filePath)
        {
            string name = Path.GetFileName(filePath);
            return string.Equals(name, ".DS_Store", StringComparison.OrdinalIgnoreCase) ||
                   string.Equals(name, "Thumbs.db", StringComparison.OrdinalIgnoreCase);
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
                string rootNorm = NormalizeDir(path);
                var files = Directory.GetFiles(rootNorm, "*", SearchOption.AllDirectories);
                var entries = new List<KeyValuePair<string, string>>(files.Length);
                foreach (var f in files)
                {
                    if (IsIgnoredMetadataFile(f)) continue;
                    string rel = f.Substring(rootNorm.Length + 1).Replace('\\', '/');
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

        static bool IsReadOnlyEntry(string path)
        {
            if (File.Exists(path))
                return (File.GetAttributes(path) & FileAttributes.ReadOnly) != 0;
            if (Directory.Exists(path))
            {
                foreach (var f in Directory.GetFiles(path, "*", SearchOption.AllDirectories))
                    if ((File.GetAttributes(f) & FileAttributes.ReadOnly) != 0) return true;
            }
            return false;
        }

        static string GetCurrentHostPluginRelPath()
        {
            if (RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
                return "x86_64/xlua.dll";
            if (RuntimeInformation.IsOSPlatform(OSPlatform.OSX))
                return "macOS/xlua.bundle";
            if (RuntimeInformation.IsOSPlatform(OSPlatform.Linux))
                return "Linux/x86_64/libxlua.so";
            return null;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern IntPtr GetModuleHandleW(string lpModuleName);

        [DllImport("/usr/lib/libSystem.B.dylib", CharSet = CharSet.Ansi)]
        static extern IntPtr dlopen(string filename, int flags);

        /// <summary>
        /// True if the current Unity Editor OS process has already loaded/mapped the
        /// native xlua plugin into memory (meaning a switch requires restarting Editor
        /// to unload the previous VM kernel cleanly across Win64, macOS, and Linux).
        /// </summary>
        public static bool IsHostNativePluginLoadedInProcess()
        {
            try
            {
                if (RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
                    return GetModuleHandleW("xlua.dll") != IntPtr.Zero;

                if (RuntimeInformation.IsOSPlatform(OSPlatform.Linux))
                {
                    if (!File.Exists("/proc/self/maps")) return false;
                    string maps = File.ReadAllText("/proc/self/maps");
                    return maps.IndexOf("libxlua.so", StringComparison.Ordinal) >= 0;
                }

                if (RuntimeInformation.IsOSPlatform(OSPlatform.OSX))
                {
                    string root = GetPackageRoot();
                    if (string.IsNullOrEmpty(root)) return false;
                    string macho = Path.Combine(root, RuntimePluginsRel, "macOS", "xlua.bundle", "Contents", "MacOS", "xlua");
                    if (!File.Exists(macho)) return false;
                    // macOS RTLD_LAZY (0x1) | RTLD_NOLOAD (0x10): probes without loading.
                    return dlopen(macho, 0x11) != IntPtr.Zero;
                }
            }
            catch
            {
                // Best-effort process probe; never fail editor operations.
            }
            return false;
        }

        static bool IsWindowsFileLocked(string path)
        {
            if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows) || !File.Exists(path))
                return false;
            try
            {
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
                    return false;
            }
            catch (IOException)
            {
                return true;
            }
            catch (UnauthorizedAccessException)
            {
                // Read-only attribute is checked separately; if not read-only and loaded, treat as locked.
                return !IsReadOnlyEntry(path) && IsHostNativePluginLoadedInProcess();
            }
        }

        // Atomic swap that NEVER truncates an in-place inode on Linux/macOS (avoiding SIGBUS
        // on mmap'd .so files) and swaps .bundle directories atomically with rollback.
        static void CopyEntryAtomic(string src, string dst)
        {
            string parent = Path.GetDirectoryName(dst);
            if (!string.IsNullOrEmpty(parent))
                Directory.CreateDirectory(parent);

            string token = Guid.NewGuid().ToString("N").Substring(0, 8);
            if (Directory.Exists(src))
            {
                string srcNorm = NormalizeDir(src);
                string staged = dst + ".xzstage." + token;
                string backup = dst + ".xzold." + token;
                try
                {
                    Directory.CreateDirectory(staged);
                    foreach (var dir in Directory.GetDirectories(srcNorm, "*", SearchOption.AllDirectories))
                    {
                        string relDir = dir.Substring(srcNorm.Length + 1);
                        Directory.CreateDirectory(Path.Combine(staged, relDir));
                    }
                    foreach (var f in Directory.GetFiles(srcNorm, "*", SearchOption.AllDirectories))
                    {
                        if (IsIgnoredMetadataFile(f)) continue;
                        string relFile = f.Substring(srcNorm.Length + 1);
                        string targetFile = Path.Combine(staged, relFile);
                        Directory.CreateDirectory(Path.GetDirectoryName(targetFile));
                        File.Copy(f, targetFile, overwrite: true);
                    }

                    bool hadExisting = Directory.Exists(dst);
                    if (hadExisting) Directory.Move(dst, backup);
                    try
                    {
                        Directory.Move(staged, dst);
                    }
                    catch
                    {
                        if (hadExisting && Directory.Exists(backup) && !Directory.Exists(dst))
                            Directory.Move(backup, dst);
                        throw;
                    }
                    if (hadExisting && Directory.Exists(backup))
                        Directory.Delete(backup, true);
                }
                finally
                {
                    if (Directory.Exists(staged))
                        try { Directory.Delete(staged, true); } catch { }
                }
                return;
            }

            string stagedFile = dst + ".xzstage." + token;
            try
            {
                File.Copy(src, stagedFile, overwrite: true);
                if (File.Exists(dst))
                    File.Delete(dst); // Unlinks inode cleanly on POSIX without O_TRUNC on mmap'd .so
                File.Move(stagedFile, dst);
            }
            finally
            {
                if (File.Exists(stagedFile))
                    try { File.Delete(stagedFile); } catch { }
            }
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
                if (entry == null || entry.files == null || entry.files.Length == 0) continue;
                var ownPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                bool allMatch = true;
                for (int j = 0; j < entry.files.Length; ++j)
                {
                    var pf = entry.files[j];
                    ownPaths.Add(pf.path);
                    string dst;
                    try { dst = ResolveSafeSubPath(runtimePlugins, pf.path); }
                    catch { allMatch = false; break; }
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
                        string extra;
                        try { extra = ResolveSafeSubPath(runtimePlugins, known); }
                        catch { allMatch = false; break; }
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
                if (e == null || e.files == null) continue;
                foreach (var pf in e.files) set.Add(pf.path);
            }
            return set;
        }

        // Restore both ancestor folder .meta files and the plugin's own .meta from Plugins~/meta/*.meta.tpl.
        static void RestoreCachedMetaIfMissing(string packageRoot, string relPath, string activeDst)
        {
            string activeRoot = Path.Combine(packageRoot, RuntimePluginsRel);
            string metaRoot = Path.Combine(packageRoot, PluginsCacheDir, "meta");
            string parentDir = Path.GetDirectoryName(activeDst);
            if (!string.IsNullOrEmpty(parentDir))
                Directory.CreateDirectory(parentDir);

            // Walk each ancestor folder segment (e.g. iOS, Android, Android/libs, Android/libs/arm64-v8a)
            var parts = relPath.Replace('\\', '/').Split('/');
            string prefix = "";
            for (int i = 0; i < parts.Length - 1; ++i)
            {
                prefix = i == 0 ? parts[i] : prefix + "/" + parts[i];
                string folderDst = Path.Combine(activeRoot, prefix.Replace('/', Path.DirectorySeparatorChar));
                Directory.CreateDirectory(folderDst);
                string folderMetaDst = folderDst + ".meta";
                if (!File.Exists(folderMetaDst))
                {
                    string folderMetaSrc = Path.Combine(metaRoot, prefix.Replace('/', Path.DirectorySeparatorChar) + ".meta.tpl");
                    if (File.Exists(folderMetaSrc))
                        File.Copy(folderMetaSrc, folderMetaDst, overwrite: false);
                }
            }

            string metaDst = activeDst + ".meta";
            if (!File.Exists(metaDst))
            {
                string metaSrc = Path.Combine(metaRoot, relPath.Replace('/', Path.DirectorySeparatorChar) + ".meta.tpl");
                if (File.Exists(metaSrc))
                    File.Copy(metaSrc, metaDst, overwrite: false);
            }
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
                case BuildTarget.XboxOne:
                case BuildTarget.WSAPlayer:
                case BuildTarget.GameCoreXboxOne:
                case BuildTarget.GameCoreXboxSeries:
                    return true;
                default:
                    // Forward-compatible guard for VisionOS / future W^X targets.
                    string name = target.ToString();
                    return string.Equals(name, "VisionOS", StringComparison.OrdinalIgnoreCase);
            }
        }

        public static string ValidateBuildTarget(string engineId, BuildTarget target)
        {
            if (!IsWxRestrictedTarget(target))
                return null;
            var manifest = LoadManifest();
            var entry = manifest != null ? manifest.Find(engineId) : null;
            bool isJit = entry != null
                ? entry.jit
                : (string.Equals(engineId, "E2", StringComparison.OrdinalIgnoreCase) ||
                   string.Equals(engineId, "jit", StringComparison.OrdinalIgnoreCase));
            if (isJit)
            {
                string label = entry != null ? entry.id : engineId;
                return "XZLua engine " + label + " (ZLuaVM JIT) is prohibited on " + target +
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
                string src, dst;
                try
                {
                    src = ResolveSafeSubPath(cacheRoot, pf.path);
                    dst = ResolveSafeSubPath(activeRoot, pf.path);
                }
                catch (Exception ex)
                {
                    issues.Add(ex.Message);
                    continue;
                }
                if (!EntryExists(src))
                {
                    issues.Add("Missing cached binary: Plugins~/" + entry.tag + "/" + pf.path);
                    continue;
                }
                string srcHash = Sha256Entry(src);
                if (!string.Equals(srcHash, pf.sha256, StringComparison.OrdinalIgnoreCase))
                    issues.Add("Checksum mismatch in Plugins~/" + entry.tag + "/" + pf.path);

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
            if (entry.files == null || entry.files.Length == 0)
                return new XZLuaSwitchResult(XZLuaSwitchStatus.IntegrityError, entry.id, "Manifest contains no plugin entries for " + entry.id + ".");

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
            var ownPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var copyPlan = new List<(XZLuaPluginFile pf, string src, string dst, bool needsCopy)>(entry.files.Length);
            var removePlan = new List<(string rel, string dst)>();
            var readOnlyFiles = new List<string>();

            // Phase 1: Full read-only preflight validation (zero disk mutations before all checks pass).
            try
            {
                for (int i = 0; i < entry.files.Length; ++i)
                {
                    var pf = entry.files[i];
                    ownPaths.Add(pf.path);
                    string src = ResolveSafeSubPath(cacheRoot, pf.path);
                    string dst = ResolveSafeSubPath(activeRoot, pf.path);
                    if (!EntryExists(src))
                        return new XZLuaSwitchResult(XZLuaSwitchStatus.IntegrityError, entry.id, "Missing binary: Plugins~/" + entry.tag + "/" + pf.path);
                    if (!string.Equals(Sha256Entry(src), pf.sha256, StringComparison.OrdinalIgnoreCase))
                        return new XZLuaSwitchResult(XZLuaSwitchStatus.IntegrityError, entry.id, "Corrupted binary checksum: Plugins~/" + entry.tag + "/" + pf.path);
                    bool needsCopy = !EntryExists(dst) || !string.Equals(Sha256Entry(dst), pf.sha256, StringComparison.OrdinalIgnoreCase);
                    if (needsCopy && EntryExists(dst) && IsReadOnlyEntry(dst))
                        readOnlyFiles.Add(pf.path);
                    copyPlan.Add((pf, src, dst, needsCopy));
                }

                foreach (var known in CollectAllKnownPluginPaths(manifest))
                {
                    if (ownPaths.Contains(known)) continue;
                    string extra = ResolveSafeSubPath(activeRoot, known);
                    if (!EntryExists(extra)) continue;
                    if (IsReadOnlyEntry(extra)) readOnlyFiles.Add(known);
                    removePlan.Add((known, extra));
                }
            }
            catch (Exception ex)
            {
                return new XZLuaSwitchResult(XZLuaSwitchStatus.IntegrityError, entry.id, "Unsafe or invalid plugin path: " + ex.Message);
            }

            // Never misclassify VCS read-only files (e.g. Perforce) as an Editor DLL lock!
            if (readOnlyFiles.Count > 0)
            {
                return new XZLuaSwitchResult(
                    XZLuaSwitchStatus.PermissionError,
                    entry.id,
                    "Cannot switch to " + entry.id + ": plugin file(s) are marked read-only (check out in VCS or clear read-only attribute first): " +
                    string.Join(", ", readOnlyFiles));
            }

            // On Windows, test the host DLL lock FIRST so we never produce a half-switched
            // mixed-engine Runtime/Plugins folder when Unity Editor holds xlua.dll open.
            string hostRel = GetCurrentHostPluginRelPath();
            bool hostLoaded = IsHostNativePluginLoadedInProcess();
            bool hostWillChange = false;
            for (int i = 0; i < copyPlan.Count; ++i)
            {
                if (!string.IsNullOrEmpty(hostRel) && string.Equals(copyPlan[i].pf.path, hostRel, StringComparison.OrdinalIgnoreCase))
                    hostWillChange = copyPlan[i].needsCopy;
                if (copyPlan[i].needsCopy && IsWindowsFileLocked(copyPlan[i].dst))
                {
                    if (saveSettings)
                    {
                        settings.engine = entry.id;
                        settings.pendingEditorRestart = true;
                        settings.Save();
                    }
                    return new XZLuaSwitchResult(
                        XZLuaSwitchStatus.PendingEditorRestart,
                        entry.id,
                        "Saved target engine " + entry.id + " without partial writes because Unity Editor currently holds " +
                        copyPlan[i].pf.path + " open. Restart Unity Editor to complete switching automatically.");
                }
            }

            // Phase 2: Transactional atomic apply (no in-place O_TRUNC on POSIX).
            var lockedFiles = new List<string>();
            var permErrors = new List<string>();
            int changed = 0;

            for (int i = 0; i < copyPlan.Count; ++i)
            {
                var item = copyPlan[i];
                try
                {
                    if (item.needsCopy)
                    {
                        CopyEntryAtomic(item.src, item.dst);
                        ++changed;
                    }
                    RestoreCachedMetaIfMissing(root, item.pf.path, item.dst);
                }
                catch (IOException)
                {
                    lockedFiles.Add(item.pf.path);
                }
                catch (UnauthorizedAccessException)
                {
                    if (IsReadOnlyEntry(item.dst)) permErrors.Add(item.pf.path);
                    else lockedFiles.Add(item.pf.path);
                }
            }

            for (int i = 0; i < removePlan.Count; ++i)
            {
                var item = removePlan[i];
                try
                {
                    RemoveEntryAndMeta(item.dst);
                    ++changed;
                }
                catch (IOException) { lockedFiles.Add(item.rel); }
                catch (UnauthorizedAccessException)
                {
                    if (IsReadOnlyEntry(item.dst)) permErrors.Add(item.rel);
                    else lockedFiles.Add(item.rel);
                }
            }

            if (permErrors.Count > 0)
            {
                return new XZLuaSwitchResult(
                    XZLuaSwitchStatus.PermissionError,
                    entry.id,
                    "Permission denied while switching to " + entry.id + " on: " + string.Join(", ", permErrors));
            }

            // On macOS/Linux, unlinking and moving a new inode succeeds on disk even when the
            // Editor process already dlopen'd the old plugin; warn clearly that restart is needed.
            bool restartNeededForLoadedHost = lockedFiles.Count == 0 && hostLoaded && hostWillChange;

            if (saveSettings)
            {
                settings.engine = entry.id;
                settings.pendingEditorRestart = lockedFiles.Count > 0 || restartNeededForLoadedHost;
                if (lockedFiles.Count == 0)
                    settings.lastAppliedEngine = entry.id;
                settings.Save();
            }

            if (allowRefresh && changed > 0)
                AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport);

            if (lockedFiles.Count > 0)
            {
                return new XZLuaSwitchResult(
                    XZLuaSwitchStatus.PendingEditorRestart,
                    entry.id,
                    "Saved target engine " + entry.id + ", but plugin(s) were locked by Unity Editor: " +
                    string.Join(", ", lockedFiles) + ". Restart Unity Editor to finish switching automatically.");
            }

            if (restartNeededForLoadedHost)
            {
                return new XZLuaSwitchResult(
                    XZLuaSwitchStatus.PendingEditorRestart,
                    entry.id,
                    "Switched disk plugins to " + entry.displayName + " (" + changed + " updated), but the previous engine (" +
                    installed + ") is already mapped into this Editor process. Restart Unity Editor so Editor Play Mode uses " + entry.id + ".");
            }

            return new XZLuaSwitchResult(
                XZLuaSwitchStatus.Applied,
                entry.id,
                "Switched XZLua engine to " + entry.displayName + " (" + changed + " plugin file(s) updated).");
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

    // Inherit BuildPlayerProcessor (callbackOrder = -200) so engine W^X validation
    // and plugin synchronization ALWAYS run BEFORE PlayerBindings.PrepareForBuild (0)
    // and BEFORE Generator.GenerateFiles() instantiates a static LuaEnv and locks xlua.dll.
    internal sealed class XZLuaEngineBuildGuard : BuildPlayerProcessor
    {
        public override int callbackOrder => -200;

        public override void PrepareForBuild(BuildPlayerContext context)
        {
            var manifest = XZLuaEngineSwitcher.LoadManifest(forceReload: true);
            if (manifest == null) return;

            var settings = XZLuaProjectSettings.Load();
            string desired = string.IsNullOrEmpty(settings.engine) ? manifest.defaultEngine : settings.engine;
            var entry = manifest.Find(desired);
            if (entry != null) desired = entry.id;

            BuildTarget target = context.BuildPlayerOptions.target;
            if (settings.enforceWxGuard)
            {
                string wxError = XZLuaEngineSwitcher.ValidateBuildTarget(desired, target);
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

            Debug.Log("[XZLua] Build verified engine=" + desired + " target=" + target + " package=" + manifest.packageVersion);
        }
    }
}
#endif
