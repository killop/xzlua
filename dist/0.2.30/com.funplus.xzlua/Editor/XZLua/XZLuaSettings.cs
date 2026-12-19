#if UNITY_2022_3_OR_NEWER && !XLUA_GENERAL
using System;
using System.IO;
using System.Text;
using UnityEngine;

namespace CSObjectWrapEditor
{
    [Serializable]
    public sealed class XZLuaPluginFile
    {
        public string path;
        public string platform;
        public long bytes;
        public string sha256;
    }

    [Serializable]
    public sealed class XZLuaEngineEntry
    {
        public string id;
        public string tag;
        public string displayName;
        public string summary;
        public bool inlineVectors;
        public bool jit;
        public string[] platforms;
        public string[] blockedPlatforms;
        public string xluaVersion;
        public string xluaCommit;
        public string xluaRepo;
        public string zluaVersion;
        public string zluaCommit;
        public string zluaRepo;
        public string zluavmCommit;
        public string zluavmRepo;
        public string zluaUsage;
        public string luaVersion;
        public XZLuaPluginFile[] files;
    }

    [Serializable]
    public sealed class XZLuaEngineManifest
    {
        public string packageName;
        public string packageVersion;
        public int protocol;
        public string defaultEngine;
        public string nativeInputs;
        public XZLuaEngineEntry[] engines;

        public XZLuaEngineEntry Find(string engineId)
        {
            if (engines == null || string.IsNullOrEmpty(engineId)) return null;
            for (int i = 0; i < engines.Length; ++i)
            {
                var entry = engines[i];
                if (entry == null) continue;
                if (string.Equals(entry.id, engineId, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(entry.tag, engineId, StringComparison.OrdinalIgnoreCase))
                    return entry;
            }
            return null;
        }
    }

    public enum XZLuaLinkScanMode
    {
        Off = 0,
        WarnOnly = 1,
        AutoPreserve = 2
    }

    public enum XZLuaSettingsLoadStatus
    {
        Missing = 0,
        Ok = 1,
        Corrupted = 2
    }

    public readonly struct XZLuaSettingsLoadResult
    {
        public readonly XZLuaSettingsLoadStatus Status;
        public readonly XZLuaProjectSettings Settings;
        public readonly string FilePath;
        public readonly string Error;

        public bool IsMissing => Status == XZLuaSettingsLoadStatus.Missing;
        public bool IsOk => Status == XZLuaSettingsLoadStatus.Ok;
        public bool IsCorrupted => Status == XZLuaSettingsLoadStatus.Corrupted;

        public XZLuaSettingsLoadResult(XZLuaSettingsLoadStatus status, XZLuaProjectSettings settings, string filePath, string error = null)
        {
            Status = status;
            Settings = settings ?? new XZLuaProjectSettings();
            FilePath = filePath ?? "";
            Error = error ?? "";
        }
    }

    [Serializable]
    public sealed class XZLuaProjectSettings
    {
        public string engine = "E1";
        public bool autoSyncOnLoad = true;
        public bool enforceWxGuard = true;
        // Persisted ONLY for deferred disk writes (e.g. Windows xlua.dll locked).
        // Transient in-process macOS/Linux restart state lives in SessionState, never VCS JSON.
        public bool pendingEditorRestart;
        public string lastAppliedEngine = "";

        // Lua CS.* static link.xml scanner settings
        public string linkScanMode = "Off"; // Off | WarnOnly | AutoPreserve
        public string[] luaSourceRoots = new[] { "Assets" };
        public string[] luaFileExtensions = new[] { ".lua", ".lua.txt" };
        public string[] linkScanExcludePrefixes = new[] { "UnityEditor.", "CSObjectWrapEditor." };
        public bool linkScanFailOnUnresolved;
        public bool linkScanExportToAssets;

        public const string RelativePath = "ProjectSettings/XZLuaSettings.json";

        public XZLuaLinkScanMode GetLinkScanMode()
        {
            return TryParseLinkScanMode(linkScanMode, out var mode) ? mode : XZLuaLinkScanMode.Off;
        }

        public static bool TryParseLinkScanMode(string raw, out XZLuaLinkScanMode mode)
        {
            if (string.Equals(raw, "Off", StringComparison.OrdinalIgnoreCase)) { mode = XZLuaLinkScanMode.Off; return true; }
            if (string.Equals(raw, "WarnOnly", StringComparison.OrdinalIgnoreCase)) { mode = XZLuaLinkScanMode.WarnOnly; return true; }
            if (string.Equals(raw, "AutoPreserve", StringComparison.OrdinalIgnoreCase)) { mode = XZLuaLinkScanMode.AutoPreserve; return true; }
            mode = XZLuaLinkScanMode.Off;
            return false;
        }

        public void SetLinkScanMode(XZLuaLinkScanMode mode)
        {
            linkScanMode = mode.ToString();
        }

        public static string FullPath =>
            Path.GetFullPath(Path.Combine(Application.dataPath, "..", RelativePath));

        public static bool IsReadOnly()
        {
            string path = FullPath;
            if (!File.Exists(path)) return false;
            try { return (File.GetAttributes(path) & FileAttributes.ReadOnly) != 0; }
            catch { return false; }
        }

        static bool HasVcsConflictMarker(string raw)
        {
            if (string.IsNullOrEmpty(raw)) return false;
            int idx = 0;
            while (idx < raw.Length)
            {
                int nl = raw.IndexOf('\n', idx);
                int len = (nl < 0 ? raw.Length : nl) - idx;
                if (len >= 7)
                {
                    if ((raw[idx] == '<' && string.CompareOrdinal(raw, idx, "<<<<<<<", 0, 7) == 0) ||
                        (raw[idx] == '=' && string.CompareOrdinal(raw, idx, "=======", 0, 7) == 0) ||
                        (raw[idx] == '>' && string.CompareOrdinal(raw, idx, ">>>>>>>", 0, 7) == 0))
                    {
                        return true;
                    }
                }
                if (nl < 0) break;
                idx = nl + 1;
            }
            return false;
        }

        public static XZLuaSettingsLoadResult LoadWithStatus()
        {
            return LoadWithStatusFromPath(FullPath);
        }

        internal static XZLuaSettingsLoadResult LoadWithStatusFromPath(string path)
        {
            if (string.IsNullOrEmpty(path) || !File.Exists(path))
                return new XZLuaSettingsLoadResult(XZLuaSettingsLoadStatus.Missing, new XZLuaProjectSettings(), path);

            string raw;
            try
            {
                raw = File.ReadAllText(path, Encoding.UTF8);
            }
            catch (Exception ex)
            {
                string msg = "Failed to read " + RelativePath + " (" + path + "): " + ex.Message;
                Debug.LogError("[XZLua] " + msg);
                return new XZLuaSettingsLoadResult(XZLuaSettingsLoadStatus.Corrupted, new XZLuaProjectSettings(), path, msg);
            }

            if (string.IsNullOrWhiteSpace(raw))
            {
                string msg = RelativePath + " (" + path + ") is empty; refusing to overwrite with defaults.";
                Debug.LogError("[XZLua] " + msg);
                return new XZLuaSettingsLoadResult(XZLuaSettingsLoadStatus.Corrupted, new XZLuaProjectSettings(), path, msg);
            }

            if (HasVcsConflictMarker(raw))
            {
                string msg = RelativePath + " (" + path + ") contains VCS merge conflict markers; refusing to overwrite or auto-sync.";
                Debug.LogError("[XZLua] " + msg);
                return new XZLuaSettingsLoadResult(XZLuaSettingsLoadStatus.Corrupted, new XZLuaProjectSettings(), path, msg);
            }

            try
            {
                var loaded = JsonUtility.FromJson<XZLuaProjectSettings>(raw);
                if (loaded == null)
                {
                    string msg = RelativePath + " (" + path + ") deserialized to null; refusing to overwrite with defaults.";
                    Debug.LogError("[XZLua] " + msg);
                    return new XZLuaSettingsLoadResult(XZLuaSettingsLoadStatus.Corrupted, new XZLuaProjectSettings(), path, msg);
                }
                if (string.IsNullOrEmpty(loaded.engine)) loaded.engine = "E1";
                if (string.IsNullOrEmpty(loaded.linkScanMode))
                {
                    loaded.linkScanMode = "Off";
                }
                else if (!TryParseLinkScanMode(loaded.linkScanMode, out _))
                {
                    Debug.LogWarning("[XZLua] Invalid linkScanMode '" + loaded.linkScanMode + "' in " + RelativePath + "; falling back to Off.");
                    loaded.linkScanMode = "Off";
                }
                if (loaded.luaSourceRoots == null || loaded.luaSourceRoots.Length == 0)
                    loaded.luaSourceRoots = new[] { "Assets" };
                if (loaded.luaFileExtensions == null || loaded.luaFileExtensions.Length == 0)
                    loaded.luaFileExtensions = new[] { ".lua", ".lua.txt" };
                // Preserve intentionally empty exclude list ([]) while defaulting null.
                if (loaded.linkScanExcludePrefixes == null)
                    loaded.linkScanExcludePrefixes = Array.Empty<string>();
                return new XZLuaSettingsLoadResult(XZLuaSettingsLoadStatus.Ok, loaded, path);
            }
            catch (Exception ex)
            {
                string msg = "Failed to parse " + RelativePath + " (" + path + "): " + ex.Message;
                Debug.LogError("[XZLua] " + msg);
                return new XZLuaSettingsLoadResult(XZLuaSettingsLoadStatus.Corrupted, new XZLuaProjectSettings(), path, msg);
            }
        }

        public static XZLuaProjectSettings Load()
        {
            return LoadWithStatus().Settings;
        }

        public void Save()
        {
            string path = FullPath;
            string dir = Path.GetDirectoryName(path);
            if (!string.IsNullOrEmpty(dir))
                Directory.CreateDirectory(dir);
            if (File.Exists(path) && (File.GetAttributes(path) & FileAttributes.ReadOnly) != 0)
                throw new UnauthorizedAccessException(RelativePath + " is marked read-only.");
            string json = (JsonUtility.ToJson(this, true) + "\n").Replace("\r\n", "\n");
            string tmp = path + ".tmp." + Guid.NewGuid().ToString("N").Substring(0, 8);
            try
            {
                File.WriteAllText(tmp, json, new UTF8Encoding(false));
                if (File.Exists(path)) File.Delete(path);
                File.Move(tmp, path);
            }
            finally
            {
                if (File.Exists(tmp))
                    try { File.Delete(tmp); } catch { }
            }
        }
    }
}
#endif
