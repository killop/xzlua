"""Pure-Python binary compliance gates for Win64, Android, Linux, macOS, and iOS plugins.

Zero external binary tools required — runs identically on Windows, macOS, and Linux
during packaging, CI, and offline unit tests.
"""
from pathlib import Path
import plistlib
import re
import struct

from freeze import check

EM_X86_64 = 62
EM_AARCH64 = 183
PT_LOAD = 1
SHT_GNU_VERNEED = 0x6FFFFFFE

CPU_TYPE_X86_64 = 0x01000007
CPU_TYPE_ARM64 = 0x0100000C
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF


def _read_cstr(buf, offset):
    if offset < 0 or offset >= len(buf):
        return ''
    end = buf.find(b'\x00', offset)
    if end < 0:
        end = len(buf)
    return buf[offset:end].decode('ascii', errors='replace')


def parse_elf64(path):
    """Parse ELF64 header, PT_LOAD alignments, and required GLIBC symbol versions."""
    data = Path(path).read_bytes()
    check(len(data) >= 64 and data[:4] == b'\x7fELF', f'not an ELF file: {path}')
    ei_class = data[4]
    ei_data = data[5]
    check(ei_class == 2 and ei_data == 1, f'expected 64-bit little-endian ELF: {path}')

    e_machine = struct.unpack_from('<H', data, 18)[0]
    e_phoff = struct.unpack_from('<Q', data, 32)[0]
    e_shoff = struct.unpack_from('<Q', data, 40)[0]
    e_phentsize, e_phnum, e_shentsize, e_shnum = struct.unpack_from('<HHHH', data, 54)

    load_aligns = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        check(off + 56 <= len(data), f'truncated ELF program header in {path}')
        p_type = struct.unpack_from('<I', data, off)[0]
        p_align = struct.unpack_from('<Q', data, off + 48)[0]
        if p_type == PT_LOAD:
            load_aligns.append(p_align)

    sections = []
    if e_shoff and e_shnum:
        for i in range(e_shnum):
            off = e_shoff + i * e_shentsize
            check(off + 64 <= len(data), f'truncated ELF section header in {path}')
            sh_type = struct.unpack_from('<I', data, off + 4)[0]
            sh_offset, sh_size = struct.unpack_from('<QQ', data, off + 24)
            sh_link, sh_info = struct.unpack_from('<II', data, off + 40)
            sections.append((sh_type, sh_offset, sh_size, sh_link, sh_info))

    glibc_versions = set()
    glibcxx_versions = set()
    for sh_type, sh_offset, sh_size, sh_link, sh_info in sections:
        if sh_type != SHT_GNU_VERNEED or sh_link >= len(sections):
            continue
        _, str_off, str_size, _, _ = sections[sh_link]
        strtab = data[str_off:str_off + str_size]
        pos = sh_offset
        end = sh_offset + sh_size
        for _ in range(sh_info):
            if pos + 16 > end:
                break
            _, vn_cnt, vn_file, vn_aux, vn_next = struct.unpack_from('<HHIII', data, pos)
            aux_pos = pos + vn_aux
            for _ in range(vn_cnt):
                if aux_pos + 16 > end:
                    break
                _, _, _, vna_name, vna_next = struct.unpack_from('<IHHII', data, aux_pos)
                ver_name = _read_cstr(strtab, vna_name)
                m = re.fullmatch(r'GLIBC_(\d+)\.(\d+)(?:\.(\d+))?', ver_name)
                if m:
                    glibc_versions.add(tuple(int(x or 0) for x in m.groups()))
                else:
                    mcxx = re.fullmatch(r'GLIBCXX_(\d+)\.(\d+)(?:\.(\d+))?', ver_name)
                    if mcxx:
                        glibcxx_versions.add(tuple(int(x or 0) for x in mcxx.groups()))
                if not vna_next:
                    break
                aux_pos += vna_next
            if not vn_next:
                break
            pos += vn_next

    return dict(
        machine=e_machine,
        load_aligns=load_aligns,
        glibc_versions=sorted(glibc_versions),
        glibcxx_versions=sorted(glibcxx_versions),
    )


def verify_win64_dll(path):
    data = Path(path).read_bytes()
    check(len(data) >= 0x40 and data[:2] == b'MZ', f'not a Win64 PE DLL: {path}')
    pe_off = struct.unpack_from('<I', data, 0x3C)[0]
    check(pe_off + 6 <= len(data) and data[pe_off:pe_off + 4] == b'PE\x00\x00', f'invalid PE header: {path}')
    machine = struct.unpack_from('<H', data, pe_off + 4)[0]
    check(machine == 0x8664, f'expected AMD64 PE DLL (0x8664), got 0x{machine:x}: {path}')


def verify_android_so(path, arch):
    info = parse_elf64(path)
    expected_machine = EM_AARCH64 if arch == 'arm64' else EM_X86_64
    check(info['machine'] == expected_machine,
          f'Android {arch} ELF machine mismatch ({info["machine"]} != {expected_machine}): {path}')
    check(info['load_aligns'], f'Android .so missing PT_LOAD segments: {path}')
    min_align = min(info['load_aligns'])
    check(min_align >= 0x4000,
          f'Android 16 KB page-size gate FAILED (PT_LOAD p_align=0x{min_align:x} < 0x4000): {path}')
    return info


def verify_linux_so(path, max_glibc=(2, 28, 999), max_glibcxx=(3, 4, 25)):
    info = parse_elf64(path)
    check(info['machine'] == EM_X86_64, f'Linux .so expected x86_64 ELF: {path}')
    limit = max_glibc if len(max_glibc) == 3 else (max_glibc[0], max_glibc[1], 999)
    bad = [v for v in info['glibc_versions'] if v > limit]
    check(not bad,
          f'Linux GLIBC compatibility gate FAILED (required {bad} > max {limit[:2]}): {path}')
    if max_glibcxx is not None:
        cxx_limit = max_glibcxx if len(max_glibcxx) == 3 else (max_glibcxx[0], max_glibcxx[1], 999)
        bad_cxx = [v for v in info.get('glibcxx_versions', ()) if v > cxx_limit]
        check(not bad_cxx,
              f'Linux GLIBCXX compatibility gate FAILED (required {bad_cxx} > max {cxx_limit}): {path}')
    return info


def verify_ios_archive(path):
    data = Path(path).read_bytes()
    check(data[:8] == b'!<arch>\n' and len(data) > 64, f'invalid iOS static library archive: {path}')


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
    stride = 20 if magic == FAT_MAGIC else 32
    cpus = set()
    for i in range(nfat):
        off = 8 + i * stride
        check(off + 4 <= len(data), f'truncated fat_arch table: {macho}')
        cpus.add(struct.unpack_from('>I', data, off)[0])
    check(CPU_TYPE_X86_64 in cpus and CPU_TYPE_ARM64 in cpus,
          f'macOS Universal2 bundle must contain both x86_64 and arm64 slices, got {sorted(hex(c) for c in cpus)}: {macho}')

    plist = plistlib.loads(plist_path.read_bytes())
    check(plist.get('CFBundleExecutable') == 'xlua', f'unexpected CFBundleExecutable in {plist_path}')
    check(bool(plist.get('CFBundleShortVersionString')), f'missing CFBundleShortVersionString in {plist_path}')
    check(bool(plist.get('CFBundleVersion')), f'missing CFBundleVersion in {plist_path}')
    if expected_version is not None:
        check(plist.get('CFBundleShortVersionString') == expected_version and
              plist.get('CFBundleVersion') == expected_version,
              f'macOS Info.plist version mismatch (expected {expected_version}): {plist}')
    return dict(cpus=sorted(cpus), plist=plist)
