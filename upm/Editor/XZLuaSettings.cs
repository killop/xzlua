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

    [Serializable]
    public sealed class XZLuaProjectSettings
    {
        public string engine = "E1";
        public bool autoSyncOnLoad = true;
        public bool enforceWxGuard = true;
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
            if (string.Equals(linkScanMode, "AutoPreserve", StringComparison.OrdinalIgnoreCase))
                return XZLuaLinkScanMode.AutoPreserve;
            if (string.Equals(linkScanMode, "WarnOnly", StringComparison.OrdinalIgnoreCase))
                return XZLuaLinkScanMode.WarnOnly;
            return XZLuaLinkScanMode.Off;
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

        public static XZLuaProjectSettings Load()
        {
            string path = FullPath;
            if (!File.Exists(path))
                return new XZLuaProjectSettings();
            try
            {
                var loaded = JsonUtility.FromJson<XZLuaProjectSettings>(File.ReadAllText(path, Encoding.UTF8));
                if (loaded == null) return new XZLuaProjectSettings();
                if (string.IsNullOrEmpty(loaded.engine)) loaded.engine = "E1";
                if (string.IsNullOrEmpty(loaded.linkScanMode)) loaded.linkScanMode = "Off";
                if (loaded.luaSourceRoots == null || loaded.luaSourceRoots.Length == 0)
                    loaded.luaSourceRoots = new[] { "Assets" };
                if (loaded.luaFileExtensions == null || loaded.luaFileExtensions.Length == 0)
                    loaded.luaFileExtensions = new[] { ".lua", ".lua.txt" };
                // Preserve intentionally empty exclude list ([]) while defaulting null.
                if (loaded.linkScanExcludePrefixes == null)
                    loaded.linkScanExcludePrefixes = Array.Empty<string>();
                return loaded;
            }
            catch (Exception ex)
            {
                Debug.LogWarning("[XZLua] Failed to read " + RelativePath + ", using defaults: " + ex.Message);
                return new XZLuaProjectSettings();
            }
        }

        public void Save()
        {
            string path = FullPath;
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            string json = (JsonUtility.ToJson(this, true) + "\n").Replace("\r\n", "\n");
            File.WriteAllText(path, json, new UTF8Encoding(false));
        }
    }
}
#endif
