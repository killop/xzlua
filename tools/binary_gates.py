"""Fail-closed pure-Python binary compliance gates for Win64, Android, Linux, macOS, iOS, and PS5 plugins.

Zero external binary tools required — runs identically on Windows, macOS, and Linux
during packaging, overlays, CI, and offline unit tests.
"""
from pathlib import Path
import plistlib
import re
import struct

from freeze import check

ET_DYN = 3
EM_X86_64 = 62
EM_AARCH64 = 183
PT_LOAD = 1
SHT_GNU_VERNEED = 0x6FFFFFFE

IMAGE_FILE_MACHINE_AMD64 = 0x8664
IMAGE_FILE_DLL = 0x2000
PE32_PLUS_MAGIC = 0x20B

CPU_TYPE_X86_64 = 0x01000007
CPU_TYPE_ARM64 = 0x0100000C
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
MH_MAGIC_64 = 0xFEEDFACF
MH_DYLIB = 6
MH_BUNDLE = 8


def _read_cstr_strict(buf, offset, label):
    check(0 <= offset < len(buf), f'string table offset {offset} out of bounds in {label}')
    end = buf.find(b'\x00', offset)
    check(end >= 0, f'unterminated string at offset {offset} in {label}')
    return buf[offset:end].decode('ascii', errors='replace')


def parse_elf64(path):
    """Fail-closed ELF64 header, PT_LOAD segment, and SHT_GNU_VERNEED parser."""
    data = Path(path).read_bytes()
    check(len(data) >= 64 and data[:4] == b'\x7fELF', f'not an ELF file: {path}')
    ei_class = data[4]
    ei_data = data[5]
    check(ei_class == 2 and ei_data == 1, f'expected 64-bit little-endian ELF: {path}')

    e_type, e_machine = struct.unpack_from('<HH', data, 16)
    e_phoff = struct.unpack_from('<Q', data, 32)[0]
    e_shoff = struct.unpack_from('<Q', data, 40)[0]
    e_phentsize, e_phnum, e_shentsize, e_shnum = struct.unpack_from('<HHHH', data, 54)

    if e_phnum > 0:
        check(e_phentsize >= 56, f'invalid ELF e_phentsize ({e_phentsize}) in {path}')
        check(e_phoff + e_phnum * e_phentsize <= len(data), f'truncated ELF program header table in {path}')

    load_segments = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, _p_flags, p_offset, p_vaddr, _p_paddr, _p_filesz, p_memsz, p_align = struct.unpack_from('<IIQQQQQQ', data, off)
        if p_type == PT_LOAD:
            load_segments.append(dict(offset=p_offset, vaddr=p_vaddr, memsz=p_memsz, align=p_align))

    sections = []
    if e_shnum > 0:
        check(e_shoff > 0 and e_shentsize >= 64, f'invalid ELF section header table in {path}')
        check(e_shoff + e_shnum * e_shentsize <= len(data), f'truncated ELF section header table in {path}')
        for i in range(e_shnum):
            off = e_shoff + i * e_shentsize
            sh_type = struct.unpack_from('<I', data, off + 4)[0]
            sh_offset, sh_size = struct.unpack_from('<QQ', data, off + 24)
            sh_link, sh_info = struct.unpack_from('<II', data, off + 40)
            sections.append((sh_type, sh_offset, sh_size, sh_link, sh_info))

    glibc_versions = set()
    glibcxx_versions = set()
    cxxabi_versions = set()
    has_glibc_private = False

    for sh_type, sh_offset, sh_size, sh_link, _sh_info in sections:
        if sh_type != SHT_GNU_VERNEED:
            continue
        check(sh_link < len(sections), f'invalid SHT_GNU_VERNEED sh_link ({sh_link}) in {path}')
        check(sh_offset + sh_size <= len(data), f'truncated SHT_GNU_VERNEED section in {path}')
        _, str_off, str_size, _, _ = sections[sh_link]
        check(str_off + str_size <= len(data), f'truncated SHT_GNU_VERNEED string table in {path}')
        strtab = data[str_off:str_off + str_size]
        if sh_size == 0:
            continue

        # Walk the vn_next linked list strictly (never trust sh_info, which may be 0 on rewritten ELFs).
        pos = sh_offset
        end = sh_offset + sh_size
        visited = set()
        while True:
            check(pos not in visited, f'cycle in SHT_GNU_VERNEED at {pos} in {path}')
            visited.add(pos)
            check(pos + 16 <= end, f'truncated Elf64_Verneed entry at {pos} in {path}')
            vn_ver, vn_cnt, _vn_file, vn_aux, vn_next = struct.unpack_from('<HHIII', data, pos)
            check(vn_ver == 1, f'unsupported Elf64_Verneed version ({vn_ver}) in {path}')
            if vn_cnt > 0:
                aux_pos = pos + vn_aux
                aux_visited = set()
                for _ in range(vn_cnt):
                    check(aux_pos not in aux_visited, f'cycle in Elf64_Vernaux at {aux_pos} in {path}')
                    aux_visited.add(aux_pos)
                    check(aux_pos + 16 <= end, f'truncated Elf64_Vernaux entry at {aux_pos} in {path}')
                    _vna_hash, _vna_flags, _vna_other, vna_name, vna_next = struct.unpack_from('<IHHII', data, aux_pos)
                    ver_name = _read_cstr_strict(strtab, vna_name, path)
                    if ver_name == 'GLIBC_PRIVATE':
                        has_glibc_private = True
                    else:
                        m = re.fullmatch(r'GLIBC_(\d+)\.(\d+)(?:\.(\d+))?', ver_name)
                        if m:
                            glibc_versions.add(tuple(int(x or 0) for x in m.groups()))
                        else:
                            mcxx = re.fullmatch(r'GLIBCXX_(\d+)\.(\d+)(?:\.(\d+))?', ver_name)
                            if mcxx:
                                glibcxx_versions.add(tuple(int(x or 0) for x in mcxx.groups()))
                            else:
                                mabi = re.fullmatch(r'CXXABI_(\d+)\.(\d+)(?:\.(\d+))?', ver_name)
                                if mabi:
                                    cxxabi_versions.add(tuple(int(x or 0) for x in mabi.groups()))
                    if vna_next == 0:
                        break
                    aux_pos += vna_next
            if vn_next == 0:
                break
            pos += vn_next

    return dict(
        e_type=e_type,
        machine=e_machine,
        load_segments=load_segments,
        load_aligns=[seg['align'] for seg in load_segments],
        glibc_versions=sorted(glibc_versions),
        glibcxx_versions=sorted(glibcxx_versions),
        cxxabi_versions=sorted(cxxabi_versions),
        has_glibc_private=has_glibc_private,
    )


def verify_win64_dll(path):
    data = Path(path).read_bytes()
    check(len(data) >= 0x40 and data[:2] == b'MZ', f'not a Win64 PE DLL: {path}')
    pe_off = struct.unpack_from('<I', data, 0x3C)[0]
    check(pe_off + 26 <= len(data) and data[pe_off:pe_off + 4] == b'PE\x00\x00', f'invalid PE header: {path}')
    machine = struct.unpack_from('<H', data, pe_off + 4)[0]
    check(machine == IMAGE_FILE_MACHINE_AMD64, f'expected AMD64 PE DLL (0x8664), got 0x{machine:x}: {path}')
    opt_size, characteristics = struct.unpack_from('<HH', data, pe_off + 20)
    check((characteristics & IMAGE_FILE_DLL) != 0,
          f'expected PE DLL (IMAGE_FILE_DLL characteristic missing, got 0x{characteristics:x}): {path}')
    check(opt_size >= 2 and pe_off + 24 + opt_size <= len(data), f'invalid/truncated PE OptionalHeader: {path}')
    opt_magic = struct.unpack_from('<H', data, pe_off + 24)[0]
    check(opt_magic == PE32_PLUS_MAGIC, f'expected PE32+ OptionalHeader (0x20b), got 0x{opt_magic:x}: {path}')


def verify_android_so(path, arch):
    check(arch in ('arm64', 'x86_64'), f'unsupported Android arch {arch!r}; expected arm64 or x86_64')
    info = parse_elf64(path)
    check(info['e_type'] == ET_DYN, f'Android .so must be ET_DYN shared object, got e_type={info["e_type"]}: {path}')
    expected_machine = EM_AARCH64 if arch == 'arm64' else EM_X86_64
    check(info['machine'] == expected_machine,
          f'Android {arch} ELF machine mismatch ({info["machine"]} != {expected_machine}): {path}')
    segs = info['load_segments']
    check(segs, f'Android .so missing PT_LOAD segments: {path}')
    for idx, seg in enumerate(segs):
        p_align = seg['align']
        check(p_align >= 0x4000 and (p_align & (p_align - 1)) == 0,
              f'Android 16 KB page-size gate FAILED on PT_LOAD[{idx}] (p_align=0x{p_align:x}): {path}')
        check((seg['vaddr'] % 0x4000) == (seg['offset'] % 0x4000),
              f'Android 16 KB congruence gate FAILED on PT_LOAD[{idx}] '
              f'(vaddr=0x{seg["vaddr"]:x} offset=0x{seg["offset"]:x}): {path}')
    return info


def verify_linux_so(path, max_glibc=(2, 28, 999), max_glibcxx=(3, 4, 25), max_cxxabi=(1, 3, 11)):
    info = parse_elf64(path)
    check(info['e_type'] == ET_DYN, f'Linux .so must be ET_DYN shared object, got e_type={info["e_type"]}: {path}')
    check(info['machine'] == EM_X86_64, f'Linux .so expected x86_64 ELF: {path}')
    check(info['load_segments'], f'Linux .so missing PT_LOAD segments: {path}')
    check(info['glibc_versions'], f'Linux .so missing SHT_GNU_VERNEED GLIBC version records (cannot verify compatibility): {path}')
    check(not info['has_glibc_private'], f'Linux .so references forbidden GLIBC_PRIVATE symbol: {path}')

    limit = max_glibc if len(max_glibc) == 3 else (max_glibc[0], max_glibc[1], 999)
    bad = [v for v in info['glibc_versions'] if v > limit]
    check(not bad,
          f'Linux GLIBC compatibility gate FAILED (required {bad} > max {limit}): {path}')
    if max_glibcxx is not None:
        cxx_limit = max_glibcxx if len(max_glibcxx) == 3 else (max_glibcxx[0], max_glibcxx[1], 999)
        bad_cxx = [v for v in info['glibcxx_versions'] if v > cxx_limit]
        check(not bad_cxx,
              f'Linux GLIBCXX compatibility gate FAILED (required {bad_cxx} > max {cxx_limit}): {path}')
    if max_cxxabi is not None:
        abi_limit = max_cxxabi if len(max_cxxabi) == 3 else (max_cxxabi[0], max_cxxabi[1], 999)
        bad_abi = [v for v in info['cxxabi_versions'] if v > abi_limit]
        check(not bad_abi,
              f'Linux CXXABI compatibility gate FAILED (required {bad_abi} > max {abi_limit}): {path}')
    return info


def _iter_ar_members(path):
    """Parse UNIX/BSD `ar` archive members strictly (fail-closed on truncation or bad header)."""
    data = Path(path).read_bytes()
    check(len(data) >= 8 and data[:8] == b'!<arch>\n', f'not a valid ar static archive: {path}')
    pos = 8
    members = []
    while pos < len(data):
        if pos % 2 == 1:
            pos += 1
        if pos >= len(data):
            break
        check(pos + 60 <= len(data), f'truncated ar member header at {pos} in {path}')
        hdr = data[pos:pos + 60]
        check(hdr[58:60] == b'`\n', f'corrupt ar member header magic at {pos} in {path}')
        raw_name = hdr[0:16].decode('ascii', errors='replace').rstrip(' ')
        size_str = hdr[48:58].decode('ascii', errors='replace').strip()
        check(size_str.isdigit(), f'invalid ar member size {size_str!r} at {pos} in {path}')
        size = int(size_str)
        body_start = pos + 60
        body_end = body_start + size
        check(body_end <= len(data), f'truncated ar member {raw_name!r} in {path}')
        name = raw_name
        payload_start = body_start
        # BSD extended filename `#1/<len>` stores the real name at the beginning of the member payload.
        if raw_name.startswith('#1/'):
            ext_str = raw_name[3:]
            check(ext_str.isdigit(), f'invalid BSD ar extended name {raw_name!r} in {path}')
            ext_len = int(ext_str)
            check(body_start + ext_len <= body_end, f'truncated BSD ar extended name in {path}')
            name = data[body_start:body_start + ext_len].rstrip(b'\x00').decode('utf8', errors='replace')
            payload_start = body_start + ext_len
        members.append((name, data[payload_start:body_end]))
        pos = body_end
    return members


def verify_ios_archive(path):
    members = _iter_ar_members(path)
    obj_count = 0
    for name, payload in members:
        if name in ('/', '//') or name.startswith('__.SYMDEF') or name.startswith('/'):
            continue
        check(len(payload) >= 32, f'truncated iOS object member {name!r} in {path}')
        magic, cputype = struct.unpack_from('<II', payload, 0)
        check(magic == MH_MAGIC_64, f'iOS archive member {name!r} is not 64-bit Mach-O (0x{magic:x}): {path}')
        check(cputype == CPU_TYPE_ARM64,
              f'iOS archive member {name!r} expected ARM64 (0x{CPU_TYPE_ARM64:x}), got 0x{cputype:x}: {path}')
        obj_count += 1
    check(obj_count > 0, f'iOS archive contains zero ARM64 Mach-O object members: {path}')
    return dict(objects=obj_count)


def verify_ps5_archive(path):
    members = _iter_ar_members(path)
    obj_count = 0
    for name, payload in members:
        if name in ('/', '//') or name.startswith('__.SYMDEF') or name.startswith('/'):
            continue
        check(len(payload) >= 64 and payload[:4] == b'\x7fELF' and payload[4] == 2 and payload[5] == 1,
              f'PS5 archive member {name!r} is not 64-bit little-endian ELF: {path}')
        machine = struct.unpack_from('<H', payload, 18)[0]
        check(machine == EM_X86_64, f'PS5 archive member {name!r} expected x86_64 ELF, got {machine}: {path}')
        obj_count += 1
    check(obj_count > 0, f'PS5 archive contains zero ELF64 x86_64 object members: {path}')
    return dict(objects=obj_count)


def verify_macos_bundle(bundle_dir, expected_version=None):
    bundle = Path(bundle_dir)
    macho = bundle / 'Contents/MacOS/xlua'
    plist_path = bundle / 'Contents/Info.plist'
    check(macho.is_file(), f'missing macOS bundle executable: {macho}')
    check(plist_path.is_file(), f'missing macOS Info.plist: {plist_path}')

    data = macho.read_bytes()
    check(len(data) >= 8, f'truncated Mach-O: {macho}')
    magic, nfat = struct.unpack_from('>II', data, 0)
    check(magic in (FAT_MAGIC, FAT_MAGIC_64), f'expected Universal2 fat Mach-O (0xCAFEBABE): {macho}')
    check(nfat >= 2, f'expected at least 2 fat Mach-O slices, got {nfat}: {macho}')
    stride = 20 if magic == FAT_MAGIC else 32
    cpus = set()
    for i in range(nfat):
        off = 8 + i * stride
        check(off + stride <= len(data), f'truncated fat_arch table at slice {i}: {macho}')
        if magic == FAT_MAGIC:
            cputype, _cpusub, slice_off, slice_size, _align = struct.unpack_from('>IIIII', data, off)
        else:
            cputype, _cpusub, slice_off, slice_size, _align, _res = struct.unpack_from('>IIQQII', data, off)
        check(slice_size >= 32 and slice_off + slice_size <= len(data),
              f'truncated fat Mach-O slice {i} (off={slice_off}, size={slice_size}): {macho}')
        s_magic, s_cpu, _s_sub, s_filetype = struct.unpack_from('<IIII', data, slice_off)
        check(s_magic == MH_MAGIC_64, f'macOS slice {i} is not 64-bit Mach-O (0x{s_magic:x}): {macho}')
        check(s_cpu == cputype, f'macOS slice {i} cputype mismatch (0x{s_cpu:x} != 0x{cputype:x}): {macho}')
        check(s_filetype in (MH_BUNDLE, MH_DYLIB),
              f'macOS slice {i} expected MH_BUNDLE/MH_DYLIB, got filetype={s_filetype}: {macho}')
        cpus.add(cputype)
    check(CPU_TYPE_X86_64 in cpus and CPU_TYPE_ARM64 in cpus,
          f'macOS Universal2 bundle must contain both x86_64 and arm64 slices, got {sorted(hex(c) for c in cpus)}: {macho}')

    plist = plistlib.loads(plist_path.read_bytes())
    check(plist.get('CFBundleExecutable') == 'xlua', f'unexpected CFBundleExecutable in {plist_path}')
    check(plist.get('CFBundlePackageType') == 'BNDL', f'unexpected CFBundlePackageType in {plist_path}')
    check(bool(plist.get('CFBundleShortVersionString')), f'missing CFBundleShortVersionString in {plist_path}')
    check(bool(plist.get('CFBundleVersion')), f'missing CFBundleVersion in {plist_path}')
    if expected_version is not None:
        check(plist.get('CFBundleShortVersionString') == expected_version and
              plist.get('CFBundleVersion') == expected_version,
              f'macOS Info.plist version mismatch (expected {expected_version}): {plist}')
    return dict(cpus=sorted(cpus), plist=plist)
