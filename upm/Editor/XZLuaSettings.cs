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
        public XZLuaEngineEntry[] engines;

        public XZLuaEngineEntry Find(string engineId)
        {
            if (engines == null || string.IsNullOrEmpty(engineId)) return null;
            for (int i = 0; i < engines.Length; ++i)
            {
                if (string.Equals(engines[i].id, engineId, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(engines[i].tag, engineId, StringComparison.OrdinalIgnoreCase))
                    return engines[i];
            }
            return null;
        }
    }

    [Serializable]
    public sealed class XZLuaProjectSettings
    {
        public string engine = "E1";
        public bool autoSyncOnLoad = true;
        public bool enforceWxGuard = true;
        public bool pendingEditorRestart;
        public string lastAppliedEngine = "";

        public const string RelativePath = "ProjectSettings/XZLuaSettings.json";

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
            string json = JsonUtility.ToJson(this, true) + "\n";
            File.WriteAllText(path, json, new UTF8Encoding(false));
        }
    }
}
#endif
