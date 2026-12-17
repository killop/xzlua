"""Build and verify Android ARM64, System V AMD64, TRC/AppStore restricted, and PS5 compile guards."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

from freeze import ROOT, check, sha
import native
from workdirs import TEST_ROOT, work_directory

REQUIRED_EXPORTS = (
    'lua_newstate',
    'xlua_pushstruct',
    'xlua_is_eq_str',
    'luaopen_socket_core',
    'luaopen_mime_core',
    'xzlua_probe_abi',
    'xzlua_probe_invoke',
    'xzlua_set_il2cpp_pcall',
    'xzlua_set_symbol_resolver',
    'xzlua_pool_init',
    'xzlua_install_import_type',
    'xzlua_push_native_cls',
    'xzlua_invalidate_codecs',
    'xzlua_record',
    'xzlua_jit_enabled',
)

RESTRICTED_REQUIRED_EXPORTS = tuple(
    s for s in REQUIRED_EXPORTS if s not in ('luaopen_socket_core', 'luaopen_mime_core')
)

FORBIDDEN_RESTRICTED_SYMS = (
    'popen',
    'pclose',
    'system',
    'tmpnam',
    'mkstemp',
    'tmpfile',
    'luaopen_socket_core',
    'luaopen_mime_core',
)

ALLOWED_NEEDED = {'libc.so', 'libm.so', 'libdl.so'}


def verify_elf(so_path, bin_dir, *, arch='arm64', luasocket=True, restricted=False):
    exe = '.exe' if os.name == 'nt' else ''
    readelf = str(bin_dir/('llvm-readelf'+exe))
    nm = str(bin_dir/('llvm-nm'+exe))
    objdump = str(bin_dir/('llvm-objdump'+exe))

    header = subprocess.check_output([readelf, '-h', str(so_path)], text=True)
    if arch == 'arm64':
        check('AArch64' in header and 'ELF64' in header, f'not ARM64 ELF64: {so_path}')
    else:
        check(('X86-64' in header or 'AMD x86-64' in header) and 'ELF64' in header,
              f'not x86_64 ELF64: {so_path}')

    dyn = subprocess.check_output([readelf, '-d', str(so_path)], text=True)
    needed = re.findall(r'\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]', dyn)
    check(set(needed).issubset(ALLOWED_NEEDED) and 'libc.so' in needed,
          f'unexpected DT_NEEDED in {so_path}: {needed}')

    defined_out = subprocess.check_output([nm, '-D', '--defined-only', str(so_path)], text=True)
    defined = {line.split()[-1] for line in defined_out.splitlines() if line.strip()}
    expected = REQUIRED_EXPORTS if luasocket else RESTRICTED_REQUIRED_EXPORTS
    missing = [s for s in expected if s not in defined]
    check(not missing, f'missing exports in {so_path}: {missing}')

    undef_out = subprocess.check_output([nm, '-D', '-u', str(so_path)], text=True)
    undef = {line.split()[-1].split('@')[0] for line in undef_out.splitlines() if line.strip()}
    bad_undef = [s for s in undef
                 if re.search(r'^(?:xlua|lua_|xzlua|zlua|il2cpp|mono_)', s)]
    check(not bad_undef, f'unexpected unresolved symbols in {so_path}: {bad_undef}')

    if restricted:
        forbidden_hits = sorted(s for s in FORBIDDEN_RESTRICTED_SYMS if s in undef or s in defined)
        check(not forbidden_hits, f'forbidden TRC/AppStore symbols in {so_path}: {forbidden_hits}')
        # Verify liolib/loslib/loadlib object files also contain zero dlopen/dlsym references.
        for stem in ('liolib', 'loslib', 'loadlib'):
            obj = so_path.parent/(stem+'.o')
            if obj.is_file():
                obj_undef = {
                    line.split()[-1].split('@')[0]
                    for line in subprocess.check_output([nm, '-u', str(obj)], text=True).splitlines()
                    if line.strip()
                }
                bad_obj = sorted(s for s in (*FORBIDDEN_RESTRICTED_SYMS, 'dlopen', 'dlsym') if s in obj_undef)
                check(not bad_obj, f'forbidden symbols in {obj}: {bad_obj}')

    host_obj = so_path.parent/'host.o'
    dis = subprocess.check_output(
        [objdump, '-d', str(host_obj)] if host_obj.is_file() else
        [objdump, '-d', '--disassemble-symbols=xzlua_probe_invoke', str(so_path)], text=True)

    result = dict(
        path=str(so_path),
        arch=arch,
        bytes=so_path.stat().st_size,
        sha256=sha(so_path.read_bytes()),
        needed=sorted(needed),
        dynsyms=len(defined),
        restricted=restricted,
        luasocket=luasocket,
    )
    if arch == 'arm64':
        # AAPCS64 register split:
        # 1) Vector3 (HFA 3x float) uses SIMD scalar regs s0, s1, s2 + fcmp
        # 2) Pod12 (3x int32 composite) passes in GPR regs x1, w2 and returns in x0, w1
        has_hfa = all(tok in dis for tok in ('s0', 's1', 's2', 'fcmp'))
        has_pod12 = all(tok in dis for tok in ('x0', 'x1', 'w2', 'w1'))
        check(has_hfa, f'AAPCS64 HFA s0-s2 instructions missing in {so_path}')
        check(has_pod12, f'AAPCS64 POD12 x0-x2 instructions missing in {so_path}')
        result['aapcs64HfaVerified'] = has_hfa
        result['aapcs64Pod12Verified'] = has_pod12
    else:
        # System V AMD64 (PS5 x86_64 & macOS x86_64) register split:
        # 1) Vector3 (3x float = 2 SSE eightbytes) uses %xmm0, %xmm1 + ucomiss
        # 2) Pod12 (3x int32 = 2 INTEGER eightbytes) passes in %rsi, %edx and returns in %rax, %edx
        has_sse_vec = all(tok in dis for tok in ('%xmm0', '%xmm1', 'ucomiss'))
        has_int_pod12 = ('%rsi' in dis and '%edx' in dis and '%rax' in dis)
        check(has_sse_vec, f'SysV AMD64 SSE xmm0-xmm1 instructions missing in {so_path}')
        check(has_int_pod12, f'SysV AMD64 INTEGER rsi/rdx/rax instructions missing in {so_path}')
        result['sysvSseVecVerified'] = has_sse_vec
        result['sysvIntPod12Verified'] = has_int_pod12
    if host_obj.is_file():
        sec_out = subprocess.check_output([readelf, '-SW', str(host_obj)], text=True)
        except_secs = re.findall(r'\.gcc_except_table\.[^\s]+', sec_out)
        bad_except = [s for s in except_secs
                      if 'runLocalFallbackIl2Cpp' not in s and 'formatFailure' not in s]
        check(not bad_except, f'unexpected cross-DSO .gcc_except_table in {host_obj}: {bad_except}')
        result['hostExceptTables'] = except_secs
    return result


def verify_ps5_preprocessor_and_static_link(work, bin_dir):
    """Compile host.cpp & layout.cpp with -D__PROSPERO__ -DXZLUA_STATIC_LIB -DXZLUA_STATIC_IL2CPP=1.

    Proves:
    1. Zero <dlfcn.h> / dlopen / dlsym references under __PROSPERO__.
    2. W^X #error fires when -D__PROSPERO__ -DZLUA_VM_NATIVE_JIT=1.
    3. Direct static IL2CPP table resolves cleanly without mono_gc_register_root.
    """
    exe = '.exe' if os.name == 'nt' else ''
    cxx = str(bin_dir/('clang++'+exe))
    nm = str(bin_dir/('llvm-nm'+exe))
    ps5_dir = work/'ps5-abi-check'
    ps5_dir.mkdir(parents=True, exist_ok=True)
    common = [
        '--target=x86_64-linux-android21', '-std=c++17', '-O2', '-fexceptions', '-fno-rtti',
        '-D__PROSPERO__=1', '-DXZLUA_STATIC_LIB=1', '-DXZLUA_STATIC_IL2CPP=1',
        '-DXLUA_NO_LUASOCKET=1', '-DLUA_COMPAT_APIINTCASTS', '-DLUA_LIB',
        '-DZLUA_FAST_METATABLE=1', '-DZLUA_VM_INLINE_VEC=1',
        '-I'+str(ROOT/'native/zluavm'), '-I'+str(ROOT/'native/xlua'), '-I'+str(ROOT/'native'),
    ]
    # 1. Confirm compile-time #error when JIT=1 under __PROSPERO__.
    jit_proc = subprocess.run(
        [cxx, *common, '-DZLUA_VM_NATIVE_JIT=1', '-fsyntax-only', str(ROOT/'native/host.cpp')],
        cwd=ps5_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    check(jit_proc.returncode != 0 and 'W^X' in jit_proc.stdout,
          'PS5 __PROSPERO__ compile-time W^X guard failed to reject JIT=1')

    # 2. Compile host.cpp and layout.cpp with JIT=0 and inspect undefined symbols.
    undef_all = set()
    for name in ('host.cpp', 'layout.cpp'):
        obj = ps5_dir/(Path(name).stem+'.o')
        proc = subprocess.run(
            [cxx, *common, '-DZLUA_VM_NATIVE_JIT=0', '-c', str(ROOT/'native'/name), '-o', str(obj)],
            cwd=ps5_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        check(proc.returncode == 0, f'PS5 __PROSPERO__ compile failed on {name}:\n{proc.stdout}')
        for line in subprocess.check_output([nm, '-u', str(obj)], text=True).splitlines():
            if line.strip():
                undef_all.add(line.split()[-1].split('@')[0])

    check('dlopen' not in undef_all and 'dlsym' not in undef_all,
          f'PS5 __PROSPERO__ objects must not reference dlopen/dlsym: {sorted(undef_all)}')
    check('mono_gc_register_root' not in undef_all,
          'PS5 static IL2CPP table must not hard-link mono_gc_register_root')
    check('il2cpp_gchandle_get_target' in undef_all and 'il2cpp_class_from_system_type' in undef_all,
          'PS5 static IL2CPP table missing expected direct il2cpp_* imports')
    return dict(
        ps5WxCompileErrorVerified=True,
        ps5NoDlfcnVerified=True,
        ps5NoHardMonoGcRootVerified=True,
        ps5StaticIl2cppSymbols=len([s for s in undef_all if s.startswith('il2cpp_')]),
    )


def run(work, ndk=None, *, include_sysv=True, include_restricted=True):
    work = work_directory(work)
    check(work.is_relative_to(TEST_ROOT.resolve()), 'use test/ for cross-platform builds')
    ndk_root, bin_dir = native.find_ndk(ndk)
    ndk_props = (ndk_root/'source.properties').read_text('utf8') if (ndk_root/'source.properties').is_file() else ''
    rev = re.search(r'Pkg\.Revision\s*=\s*(\S+)', ndk_props)

    # Confirm iOS and PS5 JIT compile-time guards raise ValueError.
    ios_jit_blocked = False
    try:
        native.compile_vm(work/'ios-jit-check', True, standard=False, target='ios-arm64')
    except ValueError:
        ios_jit_blocked = True
    check(ios_jit_blocked, 'iOS target must reject JIT builds')

    ps5_jit_blocked = False
    try:
        native.compile_vm(work/'ps5-jit-check', True, standard=False, target='ps5')
    except ValueError:
        ps5_jit_blocked = True
    check(ps5_jit_blocked, 'PS5 target must reject JIT builds')

    engines = {}
    for name, jit, std in (('bridge', False, True), ('aot', False, False), ('jit', True, False)):
        so = native.compile_vm(work/name, jit, standard=std, target='android-arm64', ndk=ndk_root)
        engines[name] = verify_elf(so, bin_dir, arch='arm64')

    report = dict(
        target='android-arm64',
        apiLevel=21,
        ndkRevision=rev[1] if rev else 'unknown',
        iosJitGuardRejected=ios_jit_blocked,
        ps5JitGuardRejected=ps5_jit_blocked,
        requiredExports=list(REQUIRED_EXPORTS),
        engines=engines,
    )

    if include_sysv:
        sysv_engines = {}
        for name, jit, std in (('bridge', False, True), ('aot', False, False), ('jit', True, False)):
            so = native.compile_vm(work/('sysv-'+name), jit, standard=std, target='android-x86_64', ndk=ndk_root)
            sysv_engines[name] = verify_elf(so, bin_dir, arch='x86_64')
        report['sysvAmd64'] = sysv_engines
        report['ps5StaticCheck'] = verify_ps5_preprocessor_and_static_link(work, bin_dir)

    if include_restricted:
        restricted_results = {}
        for arch, target in (('arm64', 'android-arm64'), ('x86_64', 'android-x86_64')):
            for name, std in (('bridge', True), ('aot', False)):
                so = native.compile_vm(work/f'restricted-{arch}-{name}', False, standard=std,
                                       target=target, ndk=ndk_root, luasocket=False, restricted=True)
                restricted_results[f'{arch}-{name}'] = verify_elf(
                    so, bin_dir, arch=arch, luasocket=False, restricted=True)
        report['restrictedNoSocket'] = restricted_results

    (work/'arm64.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf8', newline='\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, default=TEST_ROOT/'arm64-verify')
    parser.add_argument('--ndk', type=Path, default=None)
    parser.add_argument('--out', type=Path, default=None)
    args = parser.parse_args()
    doc = run(args.work, ndk=args.ndk)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(doc, indent=2)+'\n', encoding='utf8', newline='\n')
    print(json.dumps(doc, indent=2))


if __name__ == '__main__':
    main()
