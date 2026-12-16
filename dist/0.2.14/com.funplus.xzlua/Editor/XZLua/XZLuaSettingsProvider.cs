#if UNITY_2022_3_OR_NEWER && !XLUA_GENERAL
using System;
using System.Collections.Generic;
using UnityEditor;
using UnityEngine;

namespace CSObjectWrapEditor
{
    public static class XZLuaSettingsProvider
    {
        static string selectedEngineId;
        static string statusMessage;
        static MessageType statusType = MessageType.None;
        static bool showAllVersions;
        static bool showPluginHashes;

        [MenuItem("XLua/XZLua Settings...", false, 100)]
        static void OpenSettingsWindow()
        {
            SettingsService.OpenProjectSettings("Project/XZLua");
        }

        [SettingsProvider]
        public static SettingsProvider CreateProvider()
        {
            return new SettingsProvider("Project/XZLua", SettingsScope.Project)
            {
                label = "XZLua",
                keywords = new HashSet<string>(new[] { "XZLua", "xLua", "ZLua", "Lua", "Engine", "JIT", "AOT", "Bridge", "FunPlus" }),
                guiHandler = DrawGui
            };
        }

        static void DrawGui(string searchContext)
        {
            var manifest = XZLuaEngineSwitcher.LoadManifest();
            var settings = XZLuaProjectSettings.Load();
            if (manifest == null || manifest.engines == null || manifest.engines.Length == 0)
            {
                EditorGUILayout.HelpBox("Unable to load Plugins~/manifest.json from com.funplus.xzlua.", MessageType.Error);
                return;
            }

            string installed = XZLuaEngineSwitcher.DetectInstalledEngine(manifest);
            if (string.IsNullOrEmpty(selectedEngineId))
                selectedEngineId = string.IsNullOrEmpty(settings.engine) ? manifest.defaultEngine : settings.engine;

            EditorGUILayout.Space(6);
            EditorGUILayout.LabelField("XZLua Runtime & Engine Settings", EditorStyles.boldLabel);
            using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
            {
                EditorGUILayout.LabelField("Package", manifest.packageName + "  v" + manifest.packageVersion + "  (Protocol " + manifest.protocol + ")");
                EditorGUILayout.LabelField("Install Source", XZLuaEngineSwitcher.GetPackageSourceLabel() + (XZLuaEngineSwitcher.IsPackageWritable() ? " (Writable)" : " (Read-Only)"));
                EditorGUILayout.LabelField("Configured Engine", settings.engine);
                EditorGUILayout.LabelField("Active Native Plugins", installed);
                EditorGUILayout.LabelField("Runtime Fast-Path Switch", XLua.XZRuntimeOptions.EnableNativeFastPath ? "Enabled (XZRuntimeOptions.EnableNativeFastPath = true)" : "Disabled (Managed C# Fallback)");
            }

            if (!XZLuaEngineSwitcher.IsPackageWritable())
            {
                EditorGUILayout.Space(4);
                EditorGUILayout.HelpBox(
                    "Package com.funplus.xzlua is currently in a read-only UPM cache (" + XZLuaEngineSwitcher.GetPackageSourceLabel() +
                    "). Default engine E1 works out of the box. To switch between D+, E1, and E2 inside Unity, embed the package into Packages/com.funplus.xzlua.",
                    MessageType.Info);
                if (GUILayout.Button("Embed Package into Packages/com.funplus.xzlua", GUILayout.Height(26)))
                    XZLuaEngineSwitcher.EmbedPackage();
            }

            if (settings.pendingEditorRestart)
            {
                EditorGUILayout.Space(4);
                EditorGUILayout.HelpBox(
                    "Target engine '" + settings.engine + "' is saved, but xlua.dll was locked by this Editor session. Restart Unity Editor to finish switching Win64 Editor plugins automatically.",
                    MessageType.Warning);
            }

            EditorGUILayout.Space(8);
            EditorGUILayout.LabelField("Runtime Engine Selection (D+ / E1 / E2)", EditorStyles.boldLabel);
            using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
            {
                for (int i = 0; i < manifest.engines.Length; ++i)
                {
                    var entry = manifest.engines[i];
                    bool isSelected = string.Equals(selectedEngineId, entry.id, StringComparison.OrdinalIgnoreCase);
                    bool isActive = string.Equals(installed, entry.id, StringComparison.OrdinalIgnoreCase);
                    string badge = isActive ? "  [ACTIVE]" : "";
                    if (string.Equals(entry.id, manifest.defaultEngine, StringComparison.OrdinalIgnoreCase))
                        badge += "  [Default]";

                    using (new EditorGUILayout.HorizontalScope())
                    {
                        if (GUILayout.Toggle(isSelected, " " + entry.displayName + badge, EditorStyles.radioButton))
                            selectedEngineId = entry.id;
                    }
                    EditorGUI.indentLevel++;
                    EditorGUILayout.LabelField(entry.summary, EditorStyles.wordWrappedMiniLabel);
                    string platText = "Platforms: " + (entry.platforms != null ? string.Join(", ", entry.platforms) : "");
                    if (entry.blockedPlatforms != null && entry.blockedPlatforms.Length > 0)
                        platText += "   |   Blocked (W^X): " + string.Join(", ", entry.blockedPlatforms);
                    EditorGUILayout.LabelField(platText, EditorStyles.miniLabel);
                    EditorGUI.indentLevel--;
                    if (i + 1 < manifest.engines.Length)
                        EditorGUILayout.Space(4);
                }
            }

            string wxWarning = XZLuaEngineSwitcher.ValidateBuildTarget(selectedEngineId, EditorUserBuildSettings.activeBuildTarget);
            if (!string.IsNullOrEmpty(wxWarning))
                EditorGUILayout.HelpBox(wxWarning, MessageType.Warning);

            var currentEntry = manifest.Find(selectedEngineId);
            if (currentEntry != null)
            {
                EditorGUILayout.Space(8);
                EditorGUILayout.LabelField("Selected Engine Upstream Compatibility & Git Commits (" + currentEntry.id + ")", EditorStyles.boldLabel);
                DrawUpstreamBox(currentEntry);
            }

            EditorGUILayout.Space(8);
            EditorGUILayout.LabelField("Build & Sync Options", EditorStyles.boldLabel);
            using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
            {
                bool autoSync = EditorGUILayout.ToggleLeft("Auto-sync native plugins on Editor launch (from ProjectSettings/XZLuaSettings.json)", settings.autoSyncOnLoad);
                bool wxGuard = EditorGUILayout.ToggleLeft("Block E2 (JIT) builds on W^X platforms (iOS / PS5 / Switch / WebGL)", settings.enforceWxGuard);
                if (autoSync != settings.autoSyncOnLoad || wxGuard != settings.enforceWxGuard)
                {
                    settings.autoSyncOnLoad = autoSync;
                    settings.enforceWxGuard = wxGuard;
                    settings.Save();
                }
            }

            EditorGUILayout.Space(8);
            using (new EditorGUILayout.HorizontalScope())
            {
                bool dirty = !string.Equals(selectedEngineId, installed, StringComparison.OrdinalIgnoreCase) ||
                             !string.Equals(selectedEngineId, settings.engine, StringComparison.OrdinalIgnoreCase);
                using (new EditorGUI.DisabledScope(!dirty && !settings.pendingEditorRestart))
                {
                    if (GUILayout.Button("Apply Engine (" + selectedEngineId + ")", GUILayout.Height(28)))
                    {
                        var res = XZLuaEngineSwitcher.ApplyEngine(selectedEngineId, saveSettings: true, allowRefresh: true);
                        statusMessage = res.Message;
                        statusType = (res.Status == XZLuaSwitchStatus.Applied || res.Status == XZLuaSwitchStatus.AlreadyActive)
                            ? MessageType.Info
                            : (res.Status == XZLuaSwitchStatus.PendingEditorRestart ? MessageType.Warning : MessageType.Error);
                    }
                }
                if (GUILayout.Button("Verify Checksums", GUILayout.Height(28), GUILayout.Width(140)))
                {
                    var issues = XZLuaEngineSwitcher.VerifyEngineChecksums(settings.engine);
                    if (issues.Count == 0)
                    {
                        statusMessage = "All plugin SHA-256 checksums verified for " + settings.engine + ".";
                        statusType = MessageType.Info;
                    }
                    else
                    {
                        statusMessage = string.Join("\n", issues);
                        statusType = MessageType.Error;
                    }
                }
            }

            if (!string.IsNullOrEmpty(statusMessage))
            {
                EditorGUILayout.Space(4);
                EditorGUILayout.HelpBox(statusMessage, statusType);
            }

            EditorGUILayout.Space(8);
            showPluginHashes = EditorGUILayout.Foldout(showPluginHashes, "Bundled Plugin Binaries & SHA-256 (" + selectedEngineId + ")", true);
            if (showPluginHashes && currentEntry != null && currentEntry.files != null)
            {
                using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
                {
                    foreach (var pf in currentEntry.files)
                    {
                        EditorGUILayout.LabelField(pf.platform + "  —  " + pf.path + " (" + pf.bytes.ToString("N0") + " B)", EditorStyles.miniBoldLabel);
                        EditorGUILayout.SelectableLabel(pf.sha256, EditorStyles.miniLabel, GUILayout.Height(16));
                    }
                }
            }

            showAllVersions = EditorGUILayout.Foldout(showAllVersions, "All Engines Compatibility Matrix (D+ / E1 / E2)", true);
            if (showAllVersions)
            {
                foreach (var entry in manifest.engines)
                {
                    EditorGUILayout.LabelField(entry.displayName, EditorStyles.miniBoldLabel);
                    DrawUpstreamBox(entry);
                }
            }
        }

        static void DrawUpstreamBox(XZLuaEngineEntry entry)
        {
            using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
            {
                DrawCommitRow("Compatible xLua", entry.xluaVersion, entry.xluaCommit);
                DrawCommitRow("Reference ZLua", entry.zluaVersion, entry.zluaCommit);
                if (!string.IsNullOrEmpty(entry.zluavmCommit))
                    DrawCommitRow("Reference ZLuaVM", "ZXLua VM", entry.zluavmCommit);
                EditorGUILayout.LabelField("Lua Core", entry.luaVersion);
                if (!string.IsNullOrEmpty(entry.zluaUsage))
                    EditorGUILayout.LabelField("Reference Scope", entry.zluaUsage, EditorStyles.wordWrappedMiniLabel);
            }
        }

        static void DrawCommitRow(string label, string version, string commit)
        {
            using (new EditorGUILayout.HorizontalScope())
            {
                EditorGUILayout.LabelField(label, version + "  (" + (commit != null && commit.Length > 12 ? commit.Substring(0, 12) : commit) + ")");
                if (GUILayout.Button("Copy SHA", GUILayout.Width(76)))
                    EditorGUIUtility.systemCopyBuffer = commit ?? "";
            }
        }
    }
}
#endif
