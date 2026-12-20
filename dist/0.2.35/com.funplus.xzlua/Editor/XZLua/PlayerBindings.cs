#if UNITY_2022_3_OR_NEWER && !XLUA_GENERAL
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEditor.Compilation;
using UnityEngine;

namespace CSObjectWrapEditor
{
    internal static class BindingGeneration
    {
        const string Signature = "XZSignatures.g.cs";
        const string LegacyHeader = "// XZLua Player bindings ";
        const string Header = "// XZLua bindings ";
        internal const string Manual = "manual";

        static string ProjectDirectory(string path)
        {
            string output = Path.GetFullPath(path).Replace('\\','/').TrimEnd('/');
            if (!output.StartsWith(Application.dataPath + "/", StringComparison.OrdinalIgnoreCase))
                throw new BuildFailedException("XZLua GenPath must be under Assets: " + output);

            // A junction below Assets must never redirect generation or cleanup
            // into a package cache, a linked SDK or another project.
            for (var dir = new DirectoryInfo(output); dir != null && dir.FullName.Length > Application.dataPath.Length; dir=dir.Parent)
                if (dir.Exists && (dir.Attributes & FileAttributes.ReparsePoint) != 0)
                    throw new BuildFailedException("XZLua GenPath traverses a link: " + dir.FullName);
            return output;
        }

        internal static string OutputDirectory() => ProjectDirectory(GeneratorConfig.common_path);

        // A previous GenPath can belong to an independent assembly. Search only
        // imported project assets, and only trust files with intact content hashes.
        static IEnumerable<string> Directories(string current)
        {
            yield return current;
            foreach (var id in AssetDatabase.FindAssets("XZSignatures", new[] { "Assets" }))
            {
                string asset = AssetDatabase.GUIDToAssetPath(id);
                if (Path.GetFileName(asset) != Signature || !asset.StartsWith("Assets/", StringComparison.Ordinal)) continue;
                string previous = ProjectDirectory(Path.GetDirectoryName(asset));
                if (string.Equals(previous,current,StringComparison.OrdinalIgnoreCase) || !File.Exists(asset)) continue;
                if (!Owned(File.ReadAllText(asset)))
                    throw new BuildFailedException("Unowned XZLua bindings at the previous GenPath: " + asset);
                yield return previous;
            }
        }

        static IEnumerable<string> AutomaticFiles(string folder)
        {
            if (!Directory.Exists(folder)) yield break;
            foreach (string file in Directory.EnumerateFiles(folder))
            {
                if (!file.EndsWith(".cs",StringComparison.OrdinalIgnoreCase) &&
                    Path.GetFileName(file) != "link.xml") continue;
                if ((File.GetAttributes(file) & FileAttributes.ReparsePoint) != 0)
                    throw new BuildFailedException("XZLua refuses to replace a linked file: " + file);
                string first;
                using (var reader = File.OpenText(file)) first = reader.ReadLine();
                if (first == null || !(first.StartsWith(Header,StringComparison.Ordinal) ||
                    first.StartsWith(LegacyHeader,StringComparison.Ordinal) ||
                    first.StartsWith("<!-- XZLua Player bindings ",StringComparison.Ordinal))) continue;
                if (!Owned(File.ReadAllText(file)))
                    throw new BuildFailedException("XZLua will not overwrite modified bindings: " + file);
                yield return file;
            }
        }

        static void Remove(string[] paths)
        {
            foreach (string path in paths)
            {
                string asset = "Assets" + path.Substring(Application.dataPath.Length).Replace('\\','/');
                if (!Owned(File.ReadAllText(path)) || !AssetDatabase.DeleteAsset(asset))
                    throw new BuildFailedException("Cannot remove obsolete XZLua binding " + asset);
            }
        }

        internal static void ClearOwned()
        {
            var owned = Directories(OutputDirectory()).SelectMany(AutomaticFiles).ToArray();
            Remove(owned);
            AssetDatabase.Refresh();
        }

        internal static string Synchronize(out bool scriptsChanged)
        {
            string output = OutputDirectory();
            var files = Render();
            string marker = "XZLuaBindings_" + Hash(string.Concat(files.Select(
                pair => pair.Key + ":" + Hash(pair.Value) + "\n")));
            var writes = new Dictionary<string,string>();
            int manualScripts = 0;
            foreach (var pair in files)
            {
                string path = Path.Combine(output, pair.Key);
                string current = File.Exists(path) ? File.ReadAllText(path).Replace("\r\n", "\n") : null;
                if (current == pair.Value && pair.Key.EndsWith(".cs", StringComparison.Ordinal))
                {
                    ++manualScripts;
                    continue;
                }
                string content = pair.Value;
                if (pair.Key.EndsWith(".cs", StringComparison.Ordinal))
                {
                    if (pair.Key == Signature)
                        content += Registration(marker);
                    content = Header + Hash(content) + "\n" + content;
                }
                else if (pair.Key == "link.xml")
                {
                    if (current == content) continue;
                    content = "<!-- XZLua Player bindings " + Hash(content) + " -->\n" + content;
                }
                else throw new BuildFailedException("Unsupported XZLua generator output: " + pair.Key);

                if (current == content) continue;
                if (current != null && !Owned(current))
                    throw new BuildFailedException("XZLua will not overwrite " + path +
                        ". Back up local changes and clear old generated code before switching to automatic generation.");
                writes[path] = content;
            }

            // A manually generated, identical set remains valid. Never remove
            // handwritten files or anything modified after automatic generation.
            var obsolete = Directories(output).SelectMany(folder => AutomaticFiles(folder)
                .Where(p => folder != output || !files.ContainsKey(Path.GetFileName(p)))).ToArray();
            if (manualScripts > 0 && (manualScripts != files.Keys.Count(k => k.EndsWith(".cs", StringComparison.Ordinal)) ||
                !XLua.DelegateBridge.Gen_Flag || writes.Count != 0 || obsolete.Length != 0))
                throw new BuildFailedException("XZLua found incomplete manual output. Clear generated code and rebuild.");
            scriptsChanged = obsolete.Length != 0 || writes.Keys.Any(p => p.EndsWith(".cs", StringComparison.Ordinal));
            if (writes.Count + obsolete.Length > 0)
            {
                Directory.CreateDirectory(output);
                foreach (var pair in writes) File.WriteAllText(pair.Key, pair.Value, new UTF8Encoding(false));
                Remove(obsolete);
                if (!scriptsChanged) AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport);
            }
            string result = manualScripts > 0 ? Manual : marker;
            Debug.Log($"XZAUTO|{files.Count}|{writes.Count}|{obsolete.Length}|{result}");
            return result;
        }

        static string Registration(string marker) =>
            "\nnamespace XLua { internal sealed partial class XZLuaModule { " +
            "protected override string ContentId => nameof(" + marker + "); } }\n" +
            "internal static class " + marker + " {}\n";

        static string Hash(string content)
        {
            using (var sha = SHA256.Create())
                return BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(content))).Replace("-", "");
        }

        static bool Owned(string text)
        {
            if (text == null) return false;
            text = text.Replace("\r\n", "\n");
            int end = text.IndexOf('\n');
            if (end < 0) return false;
            string first = text.Substring(0,end);
            string hash = Hash(text.Substring(end+1));
            return first == Header + hash || first == LegacyHeader + hash ||
                   first == "<!-- XZLua Player bindings " + hash + " -->";
        }

        // Renaming a bound member can prevent the new user assembly from
        // loading. Temporarily exclude the old generated set from the Editor
        // so the next Play can regenerate it against the new declarations.
        internal static void RecoverStaleScripts(CompilerMessage[] messages)
        {
            var sources = Directories(OutputDirectory()).SelectMany(AutomaticFiles)
                .Where(p => p.EndsWith(".cs",StringComparison.Ordinal))
                .ToDictionary(p => Path.GetFullPath(p),p => File.ReadAllText(p).Replace("\r\n", "\n"),StringComparer.OrdinalIgnoreCase);
            bool IsAutomatic(string text) => text.StartsWith(Header, StringComparison.Ordinal) && Owned(text);
            if (!messages.Any(m => m.type == CompilerMessageType.Error && !string.IsNullOrEmpty(m.file) &&
                    sources.TryGetValue(Path.GetFullPath(m.file), out var text) && IsAutomatic(text))) return;
            foreach (var source in sources)
            {
                if (!IsAutomatic(source.Value)) continue;
                string body = "#if false\n" + source.Value.Substring(source.Value.IndexOf('\n')+1) +
                    "\n#endif\n";
                File.WriteAllText(source.Key, LegacyHeader + Hash(body) + "\n" + body, new UTF8Encoding(false));
            }
            Debug.LogWarning("XZLua deferred stale generated bindings until the next Play or build.");
            AssetDatabase.Refresh();
        }

        static SortedDictionary<string,string> Render()
        {
            string original = GeneratorConfig.common_path;
            string temp = FileUtil.GetUniqueTempPathInProject();
            try
            {
                GeneratorConfig.common_path = Path.GetFullPath(temp).Replace('\\','/') + "/";
                Generator.GenerateFiles();
                var files = new SortedDictionary<string,string>(StringComparer.Ordinal);
                foreach (string path in Directory.GetFiles(temp))
                {
                    string text = File.ReadAllText(path).Replace("\r\n","\n");
                    if (string.IsNullOrWhiteSpace(text)) throw new BuildFailedException("Empty XZLua output: " + path);
                    files.Add(Path.GetFileName(path), text);
                }
                if (!files.ContainsKey(Signature) || !files.ContainsKey("DelegatesGensBridge.cs") ||
                    !files.ContainsKey("XLuaGenAutoRegister.cs") || !files.ContainsKey("link.xml"))
                    throw new BuildFailedException("Incomplete XZLua generation.");
                return files;
            }
            finally
            {
                GeneratorConfig.common_path = original;
                FileUtil.DeleteFileOrDirectory(temp);
            }
        }
    }

    internal static class EditorPlayBindings
    {
        const string Ready = "XZLua.Bindings.Ready";
        const string PendingPlay = "XZLua.Bindings.PendingPlay";

        // SessionState survives Play Mode domain reloads. A script compilation
        // invalidates the declaration set, even when domain reload is disabled.
        [InitializeOnLoadMethod]
        static void Install()
        {
            EditorApplication.playModeStateChanged += OnPlay;
            CompilationPipeline.compilationStarted += _ => SessionState.EraseString(Ready);
            CompilationPipeline.assemblyCompilationFinished += AfterCompilation;
            if (SessionState.GetString(PendingPlay, "") != "")
                EditorApplication.delayCall += ResumePlay;
        }

        static void AfterCompilation(string assembly, CompilerMessage[] messages)
        {
            if (!messages.Any(m => m.type == CompilerMessageType.Error)) return;
            SessionState.EraseString(PendingPlay);
            if (BuildPipeline.isBuildingPlayer || !XLua.DelegateBridge.Gen_Flag) return;
            EditorApplication.delayCall += () => BindingGeneration.RecoverStaleScripts(messages);
        }

        static bool Loaded(string marker) =>
            marker.Length != 0 && XLua.DelegateBridge.Gen_Flag &&
            XLua.SignatureCalls.ActiveId == marker;

        static void OnPlay(PlayModeStateChange state)
        {
            if (state != PlayModeStateChange.ExitingEditMode ||
                Loaded(SessionState.GetString(Ready, ""))) return;
            try
            {
                var marker = BindingGeneration.Synchronize(out bool scriptsChanged);
                if (!scriptsChanged && Loaded(marker))
                {
                    SessionState.SetString(Ready, marker);
                    return;
                }
                // The current domain cannot use newly written sources. Cancel
                // this transition and resume exactly once in the new domain.
                EditorApplication.ExitPlaymode();
                SessionState.SetString(PendingPlay, marker);
                EditorApplication.delayCall += () =>
                {
                    AssetDatabase.Refresh();
                    if (!EditorApplication.isCompiling)
                        CompilationPipeline.RequestScriptCompilation();
                };
            }
            catch
            {
                EditorApplication.ExitPlaymode();
                throw;
            }
        }

        static void ResumePlay()
        {
            PlayerBindings.ConfigureIl2CppGuardPluginDelegate();
            string marker = SessionState.GetString(PendingPlay, "");
            SessionState.EraseString(PendingPlay);
            if (marker.Length == 0) return;
            if (!Loaded(marker))
            {
                Debug.LogError("XZLua failed to load the generated bindings. Play Mode cancelled.");
                return;
            }
            SessionState.SetString(Ready, marker);
            EditorApplication.EnterPlaymode();
        }
    }

    internal sealed class PlayerBindings : BuildPlayerProcessor, IPostBuildPlayerScriptDLLs, IPostprocessBuildWithReport
    {
        static string expected;
        static bool hasActiveBuildTarget;
        static BuildTarget activeBuildTarget;
        static int buildSubtarget;
        internal static int LastBuildSubtarget => buildSubtarget;

        internal static void SetActiveBuildContext(BuildTarget target, int subtarget)
        {
            activeBuildTarget = target;
            buildSubtarget = subtarget;
            hasActiveBuildTarget = true;
            ConfigureIl2CppGuardPluginDelegate();
        }

        internal static void ClearActiveBuildContext()
        {
            hasActiveBuildTarget = false;
        }

        // Unity 2022.3 Bee ignores defineConstraints on native .cpp source plugins;
        // bind PluginImporter.SetIncludeInBuildDelegate dynamically for ALL delivery
        // layouts (com.funplus.xzlua, com.xzlua.runtime, and standalone Assets/) so
        // XZLuaIl2CppGuard.cpp is strictly included only on IL2CPP builds and excluded
        // on Standalone/Android Mono builds.
        internal static void ConfigureIl2CppGuardPluginDelegate()
        {
            try
            {
                var guids = AssetDatabase.FindAssets("XZLuaIl2CppGuard");
                if (guids == null || guids.Length == 0) return;
                foreach (var guid in guids)
                {
                    string assetPath = AssetDatabase.GUIDToAssetPath(guid);
                    if (string.IsNullOrEmpty(assetPath) ||
                        !assetPath.EndsWith("/XZLuaIl2CppGuard.cpp", StringComparison.OrdinalIgnoreCase))
                        continue;
                    var importer = AssetImporter.GetAtPath(assetPath) as PluginImporter;
                    if (importer == null) continue;
                    importer.SetIncludeInBuildDelegate(_ =>
                    {
                        BuildTarget t = hasActiveBuildTarget ? activeBuildTarget : EditorUserBuildSettings.activeBuildTarget;
                        int st = hasActiveBuildTarget
                            ? buildSubtarget
                            : (BuildPipeline.GetBuildTargetGroup(t) == BuildTargetGroup.Standalone
                                ? (int)EditorUserBuildSettings.standaloneBuildSubtarget
                                : 0);
                        return Enabled(t, st);
                    });
                }
            }
            catch { }
        }

        internal static bool Enabled(BuildTarget target, int subtarget = 0)
        {
            var group = BuildPipeline.GetBuildTargetGroup(target);
            var named = group == BuildTargetGroup.Standalone && subtarget == (int)StandaloneBuildSubtarget.Server
                ? UnityEditor.Build.NamedBuildTarget.Server
                : UnityEditor.Build.NamedBuildTarget.FromBuildTargetGroup(group);
            return PlayerSettings.GetScriptingBackend(named) == ScriptingImplementation.IL2CPP;
        }

        public override void PrepareForBuild(BuildPlayerContext context)
        {
            expected = null;
            SetActiveBuildContext(context.BuildPlayerOptions.target, context.BuildPlayerOptions.subtarget);
            if (!Enabled(context.BuildPlayerOptions.target, buildSubtarget)) return;
            // Always re-evaluate the current configuration before a build.
            expected = BindingGeneration.Synchronize(out bool scriptsChanged);
            if (scriptsChanged) AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport);
        }

        public void OnPostprocessBuild(BuildReport report)
        {
            ClearActiveBuildContext();
        }

        public void OnPostBuildPlayerScriptDLLs(BuildReport report)
        {
            if (!Enabled(report.summary.platform, buildSubtarget)) return;
            if (expected == BindingGeneration.Manual && XLua.DelegateBridge.Gen_Flag) return;
            // The project module can be compiled into Assembly-CSharp or an
            // independent asmdef. Never assume that Runtime owns the marker.
            string dll = CompilationPipeline.GetAssemblyNameFromScriptPath(
                "Assets" + BindingGeneration.OutputDirectory().Substring(Application.dataPath.Length) + "/XZSignatures.g.cs");
            // The compiler stores type identifiers as UTF-8 in the metadata string heap.
            // Read the Player copy only, without loading a duplicate assembly into Mono.
            if (expected != null && expected != BindingGeneration.Manual && report.GetFiles().Any(f => f.role == "ManagedLibrary" &&
                (string.IsNullOrEmpty(dll) || Path.GetFileNameWithoutExtension(f.path) == Path.GetFileNameWithoutExtension(dll)) &&
                Encoding.ASCII.GetString(File.ReadAllBytes(f.path)).Contains(expected)))
            {
                Debug.Log("XZCOMPILED|" + expected);
                return;
            }
            throw new BuildFailedException("XZLua bindings are missing or stale in the compiled Player " + dll);
        }
    }
}
#endif
