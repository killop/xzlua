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
        // Disk plugins are 100% synced and valid for Player builds & CLI, but the current
        // Editor OS process already mapped the previous native library (macOS/Linux) so
        // Editor Play Mode needs a restart to load the new kernel.
        AppliedRestartEditor,
        // Disk switch could NOT complete because Unity Editor holds the plugin file open
        // (e.g. Windows xlua.dll). Restart Unity Editor so SyncOnEditorLoad completes it.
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

        public bool DiskSynced =>
            Status == XZLuaSwitchStatus.Applied ||
            Status == XZLuaSwitchStatus.AlreadyActive ||
            Status == XZLuaSwitchStatus.AppliedRestartEditor;
    }

    [InitializeOnLoad]
    public static class XZLuaEngineSwitcher
    {
        public const string PackageName = "com.funplus.xzlua";
        const string PluginsCacheDir = "Plugins~";
        const string RuntimePluginsRel = "Runtime/Plugins";

        // Per-OS-process transient state (survives Domain Reload, resets automatically on Editor restart).
        const string SessionRestartNeededKey = "XZLua.EditorRestartNeeded";
        const string SessionRestartReasonKey = "XZLua.EditorRestartReason";

        static XZLuaEngineManifest cachedManifest;
        static string cachedManifestRoot;

        static XZLuaEngineSwitcher()
        {
            EditorApplication.delayCall += SyncOnEditorLoad;
            EditorApplication.delayCall += ConfigureIl2CppGuardPluginDelegate;
        }

        internal static void SetActiveBuildContext(BuildTarget target, int subtarget)
        {
            PlayerBindings.SetActiveBuildContext(target, subtarget);
        }

        internal static void ConfigureIl2CppGuardPluginDelegate()
        {
            PlayerBindings.ConfigureIl2CppGuardPluginDelegate();
        }

        public static bool IsEditorRestartRequired() => SessionState.GetBool(SessionRestartNeededKey, false);

        public static string GetEditorRestartReason() => SessionState.GetString(SessionRestartReasonKey, "");

        static void MarkEditorRestartRequired(string reason)
        {
            SessionState.SetBool(SessionRestartNeededKey, true);
            SessionState.SetString(SessionRestartReasonKey, reason ?? "");
        }

        static void SyncOnEditorLoad()
        {
            if (Application.isPlaying) return;
            var load = XZLuaProjectSettings.LoadWithStatus();
            if (load.IsCorrupted)
            {
                Debug.LogError("[XZLua] Skipping automatic engine sync because " + XZLuaProjectSettings.RelativePath +
                    " could not be parsed (" + load.FilePath + "): " + load.Error);
                return;
            }
            var settings = load.Settings;
            if (!settings.autoSyncOnLoad && !settings.pendingEditorRestart) return;
            var manifest = LoadManifest();
            if (manifest == null) return;
            string desired = string.IsNullOrEmpty(settings.engine) ? manifest.defaultEngine : settings.engine;
            var entry = manifest.Find(desired);
            if (entry != null) desired = entry.id;
            string installed = DetectInstalledEngine(manifest);
            if (string.Equals(installed, desired, StringComparison.OrdinalIgnoreCase))
            {
                // On fresh install (Missing settings file), do not dirty ProjectSettings/ when active engine already matches default.
                if (load.IsMissing) return;
                // Clear ONLY disk-deferred flag (never clear SessionState in-process restart warning on Domain Reload).
                if (settings.pendingEditorRestart || !string.Equals(settings.lastAppliedEngine, desired, StringComparison.OrdinalIgnoreCase))
                {
                    settings.pendingEditorRestart = false;
                    settings.lastAppliedEngine = desired;
                    try { settings.Save(); }
                    catch (Exception ex) { Debug.LogWarning("[XZLua] Could not update " + XZLuaProjectSettings.RelativePath + ": " + ex.Message); }
                }
                return;
            }
            if (!IsPackageWritable())
            {
                Debug.LogWarning("[XZLua] Package is read-only (" + GetPackageSourceLabel() + "): active engine is " +
                    installed + " while " + XZLuaProjectSettings.RelativePath + " requests " + desired +
                    ". Embed com.funplus.xzlua into Packages/ to switch engines.");
                return;
            }
            var result = ApplyEngine(desired, saveSettings: load.IsOk, allowRefresh: true);
            if (result.Status == XZLuaSwitchStatus.Applied)
                Debug.Log("[XZLua] Auto-synced native engine to " + desired + " from " + XZLuaProjectSettings.RelativePath);
            else if (result.Status == XZLuaSwitchStatus.AppliedRestartEditor ||
                     result.Status == XZLuaSwitchStatus.PendingEditorRestart ||
                     result.Status == XZLuaSwitchStatus.PermissionError)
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
            if (forceReload)
            {
                cachedManifest = null;
                cachedManifestRoot = null;
            }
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
                relNorm.EndsWith("/", StringComparison.Ordinal) || relNorm.Contains(":"))
                throw new InvalidOperationException("Invalid or absolute plugin path is forbidden: " + relPath);
            var segments = relNorm.Split('/');
            for (int i = 0; i < segments.Length; ++i)
            {
                if (segments[i].Length == 0 || segments[i] == ".." || segments[i] == ".")
                    throw new InvalidOperationException("Empty or relative traversal segment in plugin path is forbidden: " + relPath);
            }
            string rootNorm = NormalizeDir(rootDir);
            string combined = Path.GetFullPath(Path.Combine(rootNorm, relNorm.Replace('/', Path.DirectorySeparatorChar)));
            string prefix = rootNorm + Path.DirectorySeparatorChar;
            var cmp = RuntimeInformation.IsOSPlatform(OSPlatform.Windows)
                ? StringComparison.OrdinalIgnoreCase
                : StringComparison.Ordinal;
            if (!combined.StartsWith(prefix, cmp))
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

        static void ClearReadOnlyFlag(string path)
        {
            if (!File.Exists(path)) return;
            try
            {
                var attr = File.GetAttributes(path);
                if ((attr & FileAttributes.ReadOnly) != 0)
                    File.SetAttributes(path, attr & ~FileAttributes.ReadOnly);
            }
            catch { }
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

        [DllImport("/usr/lib/libSystem.B.dylib")]
        static extern uint _dyld_image_count();

        [DllImport("/usr/lib/libSystem.B.dylib")]
        static extern IntPtr _dyld_get_image_name(uint imageIndex);

        /// <summary>
        /// True if the current Unity Editor OS process has already loaded/mapped the
        /// native xlua plugin into memory. Uses zero-side-effect OS probes:
        /// Win64 GetModuleHandleW, Linux /proc/self/maps exact suffix, macOS _dyld_image_*
        /// (no dlopen refcount leak and works even after xlua.bundle inode replacement).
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
                    foreach (var line in File.ReadLines("/proc/self/maps"))
                    {
                        string trimmed = line.TrimEnd();
                        if (trimmed.EndsWith("/libxlua.so", StringComparison.Ordinal) ||
                            trimmed.EndsWith("/libxlua.so (deleted)", StringComparison.Ordinal))
                            return true;
                    }
                    return false;
                }

                if (RuntimeInformation.IsOSPlatform(OSPlatform.OSX))
                {
                    uint count = _dyld_image_count();
                    for (uint i = 0; i < count; ++i)
                    {
                        IntPtr ptr = _dyld_get_image_name(i);
                        if (ptr == IntPtr.Zero) continue;
                        string img = Marshal.PtrToStringAnsi(ptr);
                        if (!string.IsNullOrEmpty(img) &&
                            img.EndsWith("/xlua.bundle/Contents/MacOS/xlua", StringComparison.OrdinalIgnoreCase))
                            return true;
                    }
                    return false;
                }
            }
            catch
            {
                // Best-effort process probe; never fail editor operations.
            }
            return false;
        }

        static bool IsWindowsFileLocked(string path, bool isHostBinary)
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
                // Only treat ACL/access error as a Windows DLL lock for the actual host binary when loaded.
                return isHostBinary && !IsReadOnlyEntry(path) && IsHostNativePluginLoadedInProcess();
            }
        }

        sealed class BackupRecord
        {
            public string Dst;
            public string BackupPath;
            public bool WasDirectory;
            public bool HadOriginal;
            public string MetaDst;
            public string MetaBackupPath;
            public bool HadMeta;
        }

        // Atomic swap using '~'-suffixed staging/backup names so Unity NEVER imports crash leftovers.
        // Always strips ReadOnly attributes copied from VCS-controlled Plugins~/ sources.
        // Registers BackupRecord into `backups` BEFORE the first filesystem move so partial failures always roll back.
        static BackupRecord CopyEntryTransactional(string src, string dst, string token, List<BackupRecord> backups = null)
        {
            string parent = Path.GetDirectoryName(dst);
            if (!string.IsNullOrEmpty(parent))
                Directory.CreateDirectory(parent);

            var rec = new BackupRecord { Dst = dst };
            if (Directory.Exists(src))
            {
                string srcNorm = NormalizeDir(src);
                string staged = dst + ".xzstage." + token + "~";
                string backup = dst + ".xzold." + token + "~";
                try
                {
                    Directory.CreateDirectory(staged);
                    foreach (var dir in Directory.GetDirectories(srcNorm, "*", SearchOption.AllDirectories))
                    {
                        if ((File.GetAttributes(dir) & FileAttributes.ReparsePoint) != 0)
                            throw new InvalidOperationException("Refusing to copy symlink directory inside plugin bundle: " + dir);
                        string relDir = dir.Substring(srcNorm.Length + 1);
                        Directory.CreateDirectory(Path.Combine(staged, relDir));
                    }
                    foreach (var f in Directory.GetFiles(srcNorm, "*", SearchOption.AllDirectories))
                    {
                        if (IsIgnoredMetadataFile(f)) continue;
                        if ((File.GetAttributes(f) & FileAttributes.ReparsePoint) != 0)
                            throw new InvalidOperationException("Refusing to copy symlink file inside plugin bundle: " + f);
                        string relFile = f.Substring(srcNorm.Length + 1);
                        string targetFile = Path.Combine(staged, relFile);
                        Directory.CreateDirectory(Path.GetDirectoryName(targetFile));
                        File.Copy(f, targetFile, overwrite: true);
                        ClearReadOnlyFlag(targetFile);
                    }

                    backups?.Add(rec);
                    rec.WasDirectory = true;
                    rec.HadOriginal = Directory.Exists(dst);
                    if (rec.HadOriginal)
                    {
                        Directory.Move(dst, backup);
                        rec.BackupPath = backup;
                    }
                    else if (File.Exists(dst))
                    {
                        File.Move(dst, backup);
                        rec.HadOriginal = true;
                        rec.WasDirectory = false;
                        rec.BackupPath = backup;
                    }

                    try
                    {
                        Directory.Move(staged, dst);
                    }
                    catch
                    {
                        if (backups == null) RestoreBackup(rec);
                        throw;
                    }
                    return rec;
                }
                finally
                {
                    if (Directory.Exists(staged))
                        try { Directory.Delete(staged, true); } catch { }
                }
            }

            string stagedFile = dst + ".xzstage." + token + "~";
            string backupFile = dst + ".xzold." + token + "~";
            try
            {
                File.Copy(src, stagedFile, overwrite: true);
                ClearReadOnlyFlag(stagedFile);

                backups?.Add(rec);
                if (File.Exists(dst))
                {
                    // Move old file out (unlinks inode cleanly on POSIX without O_TRUNC, and allows full rollback).
                    File.Move(dst, backupFile);
                    rec.HadOriginal = true;
                    rec.WasDirectory = false;
                    rec.BackupPath = backupFile;
                }
                else if (Directory.Exists(dst))
                {
                    Directory.Move(dst, backupFile);
                    rec.HadOriginal = true;
                    rec.WasDirectory = true;
                    rec.BackupPath = backupFile;
                }

                try
                {
                    File.Move(stagedFile, dst);
                }
                catch
                {
                    if (backups == null) RestoreBackup(rec);
                    throw;
                }
                return rec;
            }
            finally
            {
                if (File.Exists(stagedFile))
                    try { File.Delete(stagedFile); } catch { }
            }
        }

        static BackupRecord RemoveEntryTransactional(string activeRoot, string dst, string token, List<BackupRecord> backups = null)
        {
            var rec = new BackupRecord { Dst = dst, MetaDst = dst + ".meta" };
            string backup = dst + ".xzold." + token + "~";
            string metaBackup = dst + ".meta.xzold." + token + "~";

            backups?.Add(rec);
            try
            {
                if (Directory.Exists(dst))
                {
                    Directory.Move(dst, backup);
                    rec.HadOriginal = true;
                    rec.WasDirectory = true;
                    rec.BackupPath = backup;
                }
                else if (File.Exists(dst))
                {
                    File.Move(dst, backup);
                    rec.HadOriginal = true;
                    rec.WasDirectory = false;
                    rec.BackupPath = backup;
                }

                if (File.Exists(rec.MetaDst))
                {
                    File.Move(rec.MetaDst, metaBackup);
                    rec.HadMeta = true;
                    rec.MetaBackupPath = metaBackup;
                }
            }
            catch
            {
                // When called standalone without an external backup log, immediately roll back any completed first move.
                if (backups == null)
                    RestoreBackup(rec);
                throw;
            }

            return rec;
        }

        static void RestoreBackup(BackupRecord rec)
        {
            if (rec == null) return;
            try
            {
                if (Directory.Exists(rec.Dst)) Directory.Delete(rec.Dst, true);
                else if (File.Exists(rec.Dst)) File.Delete(rec.Dst);
            }
            catch { }

            if (rec.HadOriginal && !string.IsNullOrEmpty(rec.BackupPath))
            {
                try
                {
                    string parent = Path.GetDirectoryName(rec.Dst);
                    if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(parent);
                    if (rec.WasDirectory && Directory.Exists(rec.BackupPath))
                        Directory.Move(rec.BackupPath, rec.Dst);
                    else if (!rec.WasDirectory && File.Exists(rec.BackupPath))
                        File.Move(rec.BackupPath, rec.Dst);
                }
                catch { }
            }

            if (rec.HadMeta && !string.IsNullOrEmpty(rec.MetaBackupPath) && File.Exists(rec.MetaBackupPath))
            {
                try
                {
                    if (File.Exists(rec.MetaDst)) File.Delete(rec.MetaDst);
                    File.Move(rec.MetaBackupPath, rec.MetaDst);
                }
                catch { }
            }
        }

        static void CleanupBackup(BackupRecord rec)
        {
            if (rec == null) return;
            if (!string.IsNullOrEmpty(rec.BackupPath))
            {
                try
                {
                    if (Directory.Exists(rec.BackupPath)) Directory.Delete(rec.BackupPath, true);
                    else if (File.Exists(rec.BackupPath)) File.Delete(rec.BackupPath);
                }
                catch { }
            }
            if (!string.IsNullOrEmpty(rec.MetaBackupPath) && File.Exists(rec.MetaBackupPath))
            {
                try { File.Delete(rec.MetaBackupPath); } catch { }
            }
        }

        static void PruneEmptyPluginAncestorDirs(string activeRoot, string removedDst)
        {
            string rootNorm = NormalizeDir(activeRoot);
            string cur = Path.GetDirectoryName(removedDst);
            while (!string.IsNullOrEmpty(cur))
            {
                string curNorm = NormalizeDir(cur);
                if (string.Equals(curNorm, rootNorm, StringComparison.OrdinalIgnoreCase) || curNorm.Length <= rootNorm.Length)
                    break;
                if (!Directory.Exists(curNorm)) break;
                // Only prune when directory has zero remaining real files or subdirs (ignoring stray backup dirs).
                bool hasAny = false;
                foreach (var entry in Directory.EnumerateFileSystemEntries(curNorm))
                {
                    if (!entry.EndsWith("~", StringComparison.Ordinal)) { hasAny = true; break; }
                }
                if (hasAny) break;
                try
                {
                    Directory.Delete(curNorm, true);
                    string dirMeta = curNorm + ".meta";
                    if (File.Exists(dirMeta)) File.Delete(dirMeta);
                }
                catch { break; }
                cur = Path.GetDirectoryName(curNorm);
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
        // Always clears ReadOnly attribute so restored .meta files remain switchable under Perforce.
        // Tracks every newly created folder or .meta in `backups` so transactional rollback leaves zero orphans.
        static void RestoreCachedMetaIfMissing(string packageRoot, string relPath, string activeDst, List<BackupRecord> backups)
        {
            string activeRoot = Path.Combine(packageRoot, RuntimePluginsRel);
            string metaRoot = Path.Combine(packageRoot, PluginsCacheDir, "meta");

            var parts = relPath.Replace('\\', '/').Split('/');
            string prefix = "";
            for (int i = 0; i < parts.Length - 1; ++i)
            {
                prefix = i == 0 ? parts[i] : prefix + "/" + parts[i];
                string folderDst = Path.Combine(activeRoot, prefix.Replace('/', Path.DirectorySeparatorChar));
                if (!Directory.Exists(folderDst))
                {
                    Directory.CreateDirectory(folderDst);
                    backups?.Add(new BackupRecord { Dst = folderDst, HadOriginal = false, WasDirectory = true });
                }
                string folderMetaDst = folderDst + ".meta";
                if (!File.Exists(folderMetaDst))
                {
                    string folderMetaSrc = Path.Combine(metaRoot, prefix.Replace('/', Path.DirectorySeparatorChar) + ".meta.tpl");
                    if (File.Exists(folderMetaSrc))
                    {
                        File.Copy(folderMetaSrc, folderMetaDst, overwrite: false);
                        ClearReadOnlyFlag(folderMetaDst);
                        backups?.Add(new BackupRecord { Dst = folderMetaDst, HadOriginal = false, WasDirectory = false });
                    }
                    else
                    {
                        Debug.LogWarning("[XZLua] Missing cached folder meta template: Plugins~/meta/" + prefix + ".meta.tpl");
                    }
                }
            }

            string parentDir = Path.GetDirectoryName(activeDst);
            if (!string.IsNullOrEmpty(parentDir) && !Directory.Exists(parentDir))
            {
                Directory.CreateDirectory(parentDir);
                backups?.Add(new BackupRecord { Dst = parentDir, HadOriginal = false, WasDirectory = true });
            }

            string metaDst = activeDst + ".meta";
            if (!File.Exists(metaDst))
            {
                string metaSrc = Path.Combine(metaRoot, relPath.Replace('/', Path.DirectorySeparatorChar) + ".meta.tpl");
                if (File.Exists(metaSrc))
                {
                    File.Copy(metaSrc, metaDst, overwrite: false);
                    ClearReadOnlyFlag(metaDst);
                    backups?.Add(new BackupRecord { Dst = metaDst, HadOriginal = false, WasDirectory = false });
                }
                else
                {
                    Debug.LogWarning("[XZLua] Missing cached plugin meta template: Plugins~/meta/" + relPath + ".meta.tpl");
                }
            }
        }

        /// <summary>
        /// Allow-list W^X guard: ONLY explicitly JIT-capable desktop/Android targets are allowed
        /// to build E2 (JIT). Every console, mobile Apple target, WebGL, Switch/Switch2, VisionOS,
        /// and any future Unity BuildTarget is rejected by default unless explicitly allow-listed.
        /// </summary>
        public static bool IsWxRestrictedTarget(BuildTarget target)
        {
            switch (target)
            {
                case BuildTarget.StandaloneWindows64:
                case BuildTarget.StandaloneOSX:
                case BuildTarget.StandaloneLinux64:
                case BuildTarget.Android:
                    return false;
                default:
                    string name = target.ToString();
                    if (string.Equals(name, "LinuxHeadlessSimulation", StringComparison.OrdinalIgnoreCase))
                        return false;
                    return true;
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
            var ownPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var pf in entry.files)
            {
                ownPaths.Add(pf.path);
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
            foreach (var known in CollectAllKnownPluginPaths(manifest))
            {
                if (ownPaths.Contains(known)) continue;
                try
                {
                    string extra = ResolveSafeSubPath(activeRoot, known);
                    if (EntryExists(extra))
                        issues.Add("Unexpected stale plugin present for " + entry.id + ": Runtime/Plugins/" + known);
                }
                catch { }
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

            var load = XZLuaProjectSettings.LoadWithStatus();
            if (load.IsCorrupted && saveSettings)
            {
                return new XZLuaSwitchResult(
                    XZLuaSwitchStatus.PermissionError,
                    entry.id,
                    "Refusing to overwrite corrupted " + XZLuaProjectSettings.RelativePath + " (" + load.FilePath + "): " + load.Error);
            }
            var settings = load.Settings;
            string installed = DetectInstalledEngine(manifest);
            if (string.Equals(installed, entry.id, StringComparison.OrdinalIgnoreCase))
            {
                if (saveSettings)
                {
                    if (XZLuaProjectSettings.IsReadOnly())
                        return new XZLuaSwitchResult(XZLuaSwitchStatus.PermissionError, entry.id, XZLuaProjectSettings.RelativePath + " is marked read-only.");
                    settings.engine = entry.id;
                    settings.lastAppliedEngine = entry.id;
                    settings.pendingEditorRestart = false;
                    try { settings.Save(); }
                    catch (Exception ex) { return new XZLuaSwitchResult(XZLuaSwitchStatus.PermissionError, entry.id, "Failed to save settings: " + ex.Message); }
                }
                if (IsEditorRestartRequired())
                    return new XZLuaSwitchResult(XZLuaSwitchStatus.AppliedRestartEditor, entry.id,
                        "Disk plugins already match " + entry.id + ", but Unity Editor still needs a restart for Editor Play Mode (" + GetEditorRestartReason() + ").");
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

            // Phase 1: Complete read-only & lock preflight (zero disk mutations before every check passes).
            if (saveSettings && XZLuaProjectSettings.IsReadOnly())
                readOnlyFiles.Add(XZLuaProjectSettings.RelativePath);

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
                    if (File.Exists(extra + ".meta") && IsReadOnlyEntry(extra + ".meta"))
                        readOnlyFiles.Add(known + ".meta");
                    // Also preflight ancestor folder .meta files that PruneEmptyPluginAncestorDirs may delete.
                    string anc = Path.GetDirectoryName(extra);
                    string normActive = Path.GetFullPath(activeRoot).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                    while (!string.IsNullOrEmpty(anc))
                    {
                        string normAnc = Path.GetFullPath(anc).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                        if (string.Equals(normAnc, normActive, StringComparison.OrdinalIgnoreCase)) break;
                        if (File.Exists(normAnc + ".meta") && IsReadOnlyEntry(normAnc + ".meta"))
                        {
                            string ancRel = normAnc.Substring(normActive.Length).TrimStart(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar).Replace('\\', '/') + ".meta";
                            if (!readOnlyFiles.Contains(ancRel)) readOnlyFiles.Add(ancRel);
                        }
                        anc = Path.GetDirectoryName(normAnc);
                    }
                    removePlan.Add((known, extra));
                }
            }
            catch (Exception ex)
            {
                return new XZLuaSwitchResult(XZLuaSwitchStatus.IntegrityError, entry.id, "Unsafe or invalid plugin path: " + ex.Message);
            }

            if (readOnlyFiles.Count > 0)
            {
                return new XZLuaSwitchResult(
                    XZLuaSwitchStatus.PermissionError,
                    entry.id,
                    "Cannot switch to " + entry.id + ": file(s) are marked read-only (check out in VCS or clear read-only attribute first): " +
                    string.Join(", ", readOnlyFiles));
            }

            string hostRel = GetCurrentHostPluginRelPath();
            bool hostLoaded = IsHostNativePluginLoadedInProcess();
            bool hostWillChange = false;
            for (int i = 0; i < copyPlan.Count; ++i)
            {
                bool isHost = !string.IsNullOrEmpty(hostRel) &&
                    string.Equals(copyPlan[i].pf.path, hostRel, StringComparison.OrdinalIgnoreCase);
                if (isHost) hostWillChange = copyPlan[i].needsCopy;
                if (copyPlan[i].needsCopy && IsWindowsFileLocked(copyPlan[i].dst, isHost))
                {
                    if (saveSettings)
                    {
                        settings.engine = entry.id;
                        settings.pendingEditorRestart = true;
                        try { settings.Save(); }
                        catch (Exception ex) { return new XZLuaSwitchResult(XZLuaSwitchStatus.PermissionError, entry.id, "Failed to save settings: " + ex.Message); }
                    }
                    return new XZLuaSwitchResult(
                        XZLuaSwitchStatus.PendingEditorRestart,
                        entry.id,
                        "Saved target engine " + entry.id + " without partial writes because Unity Editor currently holds " +
                        copyPlan[i].pf.path + " open. Restart Unity Editor to complete switching automatically.");
                }
            }
            for (int i = 0; i < removePlan.Count; ++i)
            {
                bool isHost = !string.IsNullOrEmpty(hostRel) &&
                    string.Equals(removePlan[i].rel, hostRel, StringComparison.OrdinalIgnoreCase);
                if (isHost) hostWillChange = true;
                if (IsWindowsFileLocked(removePlan[i].dst, isHost) ||
                    IsWindowsFileLocked(removePlan[i].dst + ".meta", false))
                {
                    if (saveSettings)
                    {
                        settings.engine = entry.id;
                        settings.pendingEditorRestart = true;
                        try { settings.Save(); }
                        catch (Exception ex) { return new XZLuaSwitchResult(XZLuaSwitchStatus.PermissionError, entry.id, "Failed to save settings: " + ex.Message); }
                    }
                    return new XZLuaSwitchResult(
                        XZLuaSwitchStatus.PendingEditorRestart,
                        entry.id,
                        "Saved target engine " + entry.id + " without partial writes because Unity Editor currently holds " +
                        removePlan[i].rel + " open. Restart Unity Editor to complete switching automatically.");
                }
            }

            // Phase 2: All-or-nothing transactional apply with full cross-file rollback on failure.
            string txToken = Guid.NewGuid().ToString("N").Substring(0, 8);
            var backups = new List<BackupRecord>(copyPlan.Count + removePlan.Count);
            int changed = 0;
            bool failedDueToLock = false;
            string failurePath = null;
            string failureReason = null;

            try
            {
                for (int i = 0; i < copyPlan.Count; ++i)
                {
                    var item = copyPlan[i];
                    failurePath = item.pf.path;
                    // Restore/create ancestor folders & .meta BEFORE CopyEntryTransactional so
                    // newly created directories (e.g. Runtime/Plugins/iOS/) are recorded in `backups`
                    // and cleaned up cleanly if a later copy/remove triggers rollback.
                    RestoreCachedMetaIfMissing(root, item.pf.path, item.dst, backups);
                    if (item.needsCopy)
                    {
                        CopyEntryTransactional(item.src, item.dst, txToken, backups);
                        ++changed;
                    }
                }

                for (int i = 0; i < removePlan.Count; ++i)
                {
                    var item = removePlan[i];
                    failurePath = item.rel;
                    RemoveEntryTransactional(activeRoot, item.dst, txToken, backups);
                    ++changed;
                }
            }
            catch (IOException ex)
            {
                failedDueToLock = true;
                failureReason = ex.Message;
            }
            catch (UnauthorizedAccessException ex)
            {
                bool isHost = !string.IsNullOrEmpty(hostRel) &&
                    string.Equals(failurePath, hostRel, StringComparison.OrdinalIgnoreCase);
                failedDueToLock = isHost && hostLoaded && RuntimeInformation.IsOSPlatform(OSPlatform.Windows);
                failureReason = ex.Message;
            }
            catch (Exception ex)
            {
                failureReason = ex.Message;
            }

            if (failureReason != null)
            {
                // Roll back ALL mutations in reverse order so Runtime/Plugins is never left half-switched.
                for (int b = backups.Count - 1; b >= 0; --b)
                    RestoreBackup(backups[b]);

                if (failedDueToLock)
                {
                    if (saveSettings)
                    {
                        settings.engine = entry.id;
                        settings.pendingEditorRestart = true;
                        try { settings.Save(); } catch { }
                    }
                    return new XZLuaSwitchResult(
                        XZLuaSwitchStatus.PendingEditorRestart,
                        entry.id,
                        "Saved target engine " + entry.id + " (rolled back partial writes) because " + failurePath +
                        " was locked by Unity Editor. Restart Unity Editor to finish switching automatically.");
                }

                return new XZLuaSwitchResult(
                    XZLuaSwitchStatus.PermissionError,
                    entry.id,
                    "Failed switching to " + entry.id + " on " + failurePath + " (all changes rolled back): " + failureReason);
            }

            // Commit succeeded: clean up backups and prune empty ancestor plugin directories (e.g. iOS/ on E2).
            for (int b = 0; b < backups.Count; ++b)
                CleanupBackup(backups[b]);
            for (int i = 0; i < removePlan.Count; ++i)
                PruneEmptyPluginAncestorDirs(activeRoot, removePlan[i].dst);

            bool restartNeededForLoadedHost = hostLoaded && hostWillChange;
            if (restartNeededForLoadedHost)
                MarkEditorRestartRequired("Previous engine (" + installed + ") remains mapped in Editor process; disk plugins are now " + entry.id + ".");

            if (saveSettings)
            {
                settings.engine = entry.id;
                settings.lastAppliedEngine = entry.id;
                settings.pendingEditorRestart = false; // Disk is 100% synced; in-process restart lives in SessionState.
                try
                {
                    settings.Save();
                }
                catch (Exception ex)
                {
                    if (allowRefresh && changed > 0)
                        AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport);
                    return new XZLuaSwitchResult(
                        XZLuaSwitchStatus.PermissionError,
                        entry.id,
                        "Switched disk plugins to " + entry.id + ", but failed to save " + XZLuaProjectSettings.RelativePath + ": " + ex.Message);
                }
            }

            if (allowRefresh && changed > 0)
                AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport);

            if (restartNeededForLoadedHost)
            {
                return new XZLuaSwitchResult(
                    XZLuaSwitchStatus.AppliedRestartEditor,
                    entry.id,
                    "Switched disk plugins to " + entry.displayName + " (" + changed + " updated; ready for Player builds). " +
                    "Restart Unity Editor so Editor Play Mode unloads the previous engine (" + installed + ").");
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
            if (!res.DiskSynced)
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
            var load = XZLuaProjectSettings.LoadWithStatus();
            if (load.IsCorrupted)
                throw new BuildFailedException("[XZLua] Corrupted settings file " + XZLuaProjectSettings.RelativePath +
                    " (" + load.FilePath + "): " + load.Error + " Fix or restore the file before building.");
            var settings = load.Settings;
            var manifest = XZLuaEngineSwitcher.LoadManifest(forceReload: true);
            string desired = string.IsNullOrEmpty(settings.engine)
                ? (manifest != null ? manifest.defaultEngine : "E1")
                : settings.engine;

            BuildTarget target = context.BuildPlayerOptions.target;
            XZLuaEngineSwitcher.SetActiveBuildContext(target, context.BuildPlayerOptions.subtarget);
            if (settings.enforceWxGuard)
            {
                string wxError = XZLuaEngineSwitcher.ValidateBuildTarget(desired, target);
                if (!string.IsNullOrEmpty(wxError))
                    throw new BuildFailedException(wxError);
            }

            if (XZLuaEngineSwitcher.GetPackageInfo() == null)
            {
                Debug.Log("[XZLua] Non-UPM source-embedded integration detected (PackageInfo is null); " +
                    "skipping UPM Plugins~/manifest.json verification for target=" + target + ".");
                return;
            }

            if (manifest == null)
                throw new BuildFailedException("[XZLua] Missing or invalid Plugins~/manifest.json in com.funplus.xzlua; refusing unverified Player build.");

            var entry = manifest.Find(desired);
            if (entry == null)
                throw new BuildFailedException("[XZLua] Unknown configured XZLua engine '" + desired + "' in " + XZLuaProjectSettings.RelativePath + ".");
            desired = entry.id;

            string installed = XZLuaEngineSwitcher.DetectInstalledEngine(manifest);
            if (!string.Equals(installed, desired, StringComparison.OrdinalIgnoreCase))
            {
                var res = XZLuaEngineSwitcher.ApplyEngine(desired, saveSettings: true, allowRefresh: true);
                if (!res.DiskSynced)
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
