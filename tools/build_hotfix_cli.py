"""Build a version-matched XLuaHotfixInject.exe CLI from this XZLua package's Editor/Hotfix.cs."""
import argparse
from pathlib import Path
import shutil
import sys

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import csc_matrix
from freeze import check
import funplus_upm
from workdirs import scratch


def build_hotfix_cli(out_exe: Path, *, pkg_dir: Path | None = None, unity_data: Path | None = None):
    """Compile Editor/Hotfix.cs (HOTFIX_ENABLE;XLUA_GENERAL) with Unity's Roslyn csc + Mono.Cecil into a runnable EXE."""
    ed = Path(unity_data) if unity_data else csc_matrix.find_unity_editor_data()
    check(ed is not None and ed.is_dir(), 'Unity 2022.3 Editor Data (Roslyn + Mono.Cecil) not found')
    cecil_dlls = sorted((ed / 'il2cpp/build/deploy').glob('Mono.Cecil*.dll'))
    check(bool(cecil_dlls), f'Mono.Cecil*.dll not found under {ed / "il2cpp/build/deploy"}')

    out_exe = Path(out_exe).resolve()
    out_exe.parent.mkdir(parents=True, exist_ok=True)
    with scratch() as tmp:
        work = Path(tmp)
        if pkg_dir is not None:
            hotfix_cs = Path(pkg_dir) / 'Editor/Hotfix.cs'
        else:
            staged = work / 'staged-pkg'
            funplus_upm.stage_managed_tree(staged)
            hotfix_cs = staged / 'Editor/Hotfix.cs'
        check(hotfix_cs.is_file(), f'Missing Editor/Hotfix.cs: {hotfix_cs}')

        net48 = csc_matrix._bcl_refs(ed, 'net48')
        rc, output, built = csc_matrix._run_csc(
            ed, work, out_exe.stem, [hotfix_cs],
            [*net48, *cecil_dlls],
            ['HOTFIX_ENABLE', 'XLUA_GENERAL'],
            target='exe',
        )
        check(rc == 0, f'Failed to compile XLuaHotfixInject CLI:\n{output}')
        shutil.copy2(built, out_exe)
        for dep in cecil_dlls:
            shutil.copy2(dep, out_exe.parent / dep.name)
    return out_exe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True, help='Destination path for XLuaHotfixInject.exe')
    parser.add_argument('--pkg', type=Path, default=None, help='Optional packaged com.funplus.xzlua directory (default: live sources)')
    parser.add_argument('--unity-data', type=Path, default=None, help='Optional Unity Editor/Data directory')
    args = parser.parse_args()
    exe = build_hotfix_cli(args.out, pkg_dir=args.pkg, unity_data=args.unity_data)
    print(f'Built version-matched Hotfix CLI: {exe}')


if __name__ == '__main__':
    main()
