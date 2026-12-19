"""Offline Lua 5.3.5 / ZLuaVM bytecode compiler for XZLua (Handoff #27).

Compiles `.lua` source files to 64-bit little-endian Lua 5.3.5 bytecode chunks
compatible with ALL XZLua engines (D+, E1, E2) across Win64, macOS, Linux,
Android ARM64, iOS ARM64, and PS5.

Supports fine-grained debug stripping:
  - Default:        keeps source, lineinfo, locvars, and upvalue names
  - --strip-locvars: strips local variable tables (0 bytes in file & runtime RAM)
                    while preserving source chunk names and exact line numbers
                    (compressed to 1 B/instruction delta on load in ZLuaVM)
  - --strip-upvalues: also strips upvalue debug names
  - -s / --strip-all: strips all debug information (equivalent to luac -s)
"""
from __future__ import annotations

import argparse
import ctypes
import os
import platform
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LUA_SIGNATURE = b"\x1bLua"
LUAC_VERSION = 0x53
LUAC_FORMAT = 0x00
LUAC_DATA = b"\x19\x93\r\n\x1a\n"
LUAC_INT = 0x5678
LUAC_NUM = 370.5

LUA_TNIL = 0
LUA_TBOOLEAN = 1
LUA_TNUMFLT = 3
LUA_TNUMINT = 3 | (1 << 4)
LUA_TSHRSTR = 4
LUA_TLNGSTR = 4 | (1 << 4)

_LUA_WRITER_CB = ctypes.CFUNCTYPE(
    ctypes.c_int,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
)


def _dist_ver_key(path: Path) -> tuple:
    """Sort dist/<ver>/... by numeric semver tuple descending (e.g. 0.2.30 > 0.2.9)."""
    try:
        rel = path.relative_to(ROOT / "dist")
        ver = rel.parts[0] if rel.parts else ""
    except ValueError:
        ver = ""
    return tuple(int(tok) if tok.isdigit() else -1 for tok in re.split(r"[^0-9]+", ver) if tok), path.as_posix()


def _sorted_dist_glob(pattern: str) -> list[Path]:
    dist_dir = ROOT / "dist"
    if not dist_dir.is_dir():
        return []
    return sorted(dist_dir.glob(pattern), key=_dist_ver_key, reverse=True)


def find_default_plugin() -> Path:
    """Locate a compatible host-architecture native xlua plugin in the workspace."""
    sysname = platform.system().lower()
    if sysname == "windows":
        candidates = [
            *_sorted_dist_glob("*/com.funplus.xzlua/Plugins~/aot/x86_64/xlua.dll"),
            *_sorted_dist_glob("*/com.funplus.xzlua/Runtime/Plugins/x86_64/xlua.dll"),
            ROOT / "test/win64/aot/xlua.dll",
            ROOT / "test/win64/bridge/xlua.dll",
        ]
    elif sysname == "darwin":
        candidates = [
            *_sorted_dist_glob("*/com.funplus.xzlua/Plugins~/aot/macOS/xlua.bundle/Contents/MacOS/xlua"),
            *_sorted_dist_glob("*/com.funplus.xzlua/Runtime/Plugins/macOS/xlua.bundle/Contents/MacOS/xlua"),
            *_sorted_dist_glob("*/com.funplus.xzlua/Plugins~/aot/xlua.bundle/Contents/MacOS/xlua"),
            *_sorted_dist_glob("*/com.funplus.xzlua/Runtime/Plugins/xlua.bundle/Contents/MacOS/xlua"),
        ]
    else:
        candidates = [
            *_sorted_dist_glob("*/com.funplus.xzlua/Plugins~/aot/Linux/x86_64/libxlua.so"),
            *_sorted_dist_glob("*/com.funplus.xzlua/Runtime/Plugins/Linux/x86_64/libxlua.so"),
            *_sorted_dist_glob("*/com.funplus.xzlua/Plugins~/aot/x86_64/libxlua.so"),
            *_sorted_dist_glob("*/com.funplus.xzlua/Runtime/Plugins/x86_64/libxlua.so"),
        ]
    for p in candidates:
        if p.is_file():
            return p
    raise FileNotFoundError(
        "No host xlua native plugin found. Pass --plugin <path> or build one with tools/native.py."
    )


def _strip_bom_and_shebang(source: bytes) -> bytes:
    """Match luaL_loadfilex skipBOM + skipcomment: strip optional UTF-8 BOM and
    leading '#...' first line while preserving a placeholder '\\n' so line 2+
    line numbers stay identical to luaL_loadfilex."""
    if source.startswith(b"\xef\xbb\xbf"):
        source = source[3:]
    if source.startswith(b"#"):
        nl = source.find(b"\n")
        if nl < 0:
            return b"\n"
        return b"\n" + source[nl + 1 :]
    return source


def _norm_path_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path.resolve())))


def strip_bytecode_debug(
    chunk: bytes,
    *,
    strip_locvars: bool = True,
    strip_upvalues: bool = False,
) -> bytes:
    """Rewrite a Lua 5.3.5 binary chunk to strip locvars (and optionally upvalue names)
    while preserving source chunk names and full lineinfo."""
    if not strip_locvars and not strip_upvalues:
        return chunk

    mv = memoryview(chunk)
    n = len(chunk)
    pos = 0
    out = bytearray()

    def read_bytes(k: int) -> bytes:
        nonlocal pos
        if pos + k > n:
            raise ValueError("truncated Lua 5.3.5 bytecode chunk")
        b = chunk[pos : pos + k]
        pos += k
        return b

    # 1. Header
    sig = read_bytes(4)
    if sig != LUA_SIGNATURE:
        raise ValueError(f"not a Lua bytecode chunk (signature={sig!r})")
    ver, fmt = struct.unpack("<BB", read_bytes(2))
    if ver != LUAC_VERSION or fmt != LUAC_FORMAT:
        raise ValueError(f"unsupported Lua bytecode version=0x{ver:02x} format={fmt}")
    luac_data = read_bytes(6)
    if luac_data != LUAC_DATA:
        raise ValueError("corrupted LUAC_DATA header")
    sz_int, sz_size_t, sz_inst, sz_integer, sz_number = struct.unpack("<BBBBB", read_bytes(5))
    int_fmt = {4: "<i", 8: "<q"}.get(sz_int)
    size_t_fmt = {4: "<I", 8: "<Q"}.get(sz_size_t)
    integer_fmt = {4: "<i", 8: "<q"}.get(sz_integer)
    number_fmt = {4: "<f", 8: "<d"}.get(sz_number)
    if not all((int_fmt, size_t_fmt, integer_fmt, number_fmt)):
        raise ValueError(
            f"unsupported target sizes int={sz_int} size_t={sz_size_t} integer={sz_integer} number={sz_number}"
        )
    chk_int = struct.unpack(integer_fmt, read_bytes(sz_integer))[0]
    chk_num = struct.unpack(number_fmt, read_bytes(sz_number))[0]
    if chk_int != LUAC_INT or chk_num != LUAC_NUM:
        raise ValueError(f"endianness/format mismatch (int={chk_int}, num={chk_num})")
    # Root upvalue count byte
    read_bytes(1)
    # Copy header + root upvalue byte verbatim
    out.extend(mv[:pos])

    def read_string_raw() -> bytes:
        start = pos
        b0 = read_bytes(1)[0]
        if b0 == 0:
            return chunk[start:pos]
        if b0 == 0xFF:
            sz = struct.unpack(size_t_fmt, read_bytes(sz_size_t))[0]
        else:
            sz = b0
        if sz > 0:
            read_bytes(sz - 1)
        return chunk[start:pos]

    def read_int() -> int:
        return struct.unpack(int_fmt, read_bytes(sz_int))[0]

    def process_function() -> None:
        # source string + fixed proto header (2 ints + 3 bytes)
        out.extend(read_string_raw())
        out.extend(read_bytes(sz_int * 2 + 3))

        # code
        ncode = read_int()
        out.extend(struct.pack(int_fmt, ncode))
        out.extend(read_bytes(ncode * sz_inst))

        # constants
        nk = read_int()
        out.extend(struct.pack(int_fmt, nk))
        for _ in range(nk):
            tag = read_bytes(1)[0]
            out.append(tag)
            if tag == LUA_TNIL:
                pass
            elif tag == LUA_TBOOLEAN:
                out.extend(read_bytes(1))
            elif tag == LUA_TNUMFLT:
                out.extend(read_bytes(sz_number))
            elif tag == LUA_TNUMINT:
                out.extend(read_bytes(sz_integer))
            elif tag in (LUA_TSHRSTR, LUA_TLNGSTR):
                out.extend(read_string_raw())
            else:
                raise ValueError(f"unknown constant tag 0x{tag:02x}")

        # upvalues
        nup = read_int()
        out.extend(struct.pack(int_fmt, nup))
        out.extend(read_bytes(nup * 2))

        # child protos
        np = read_int()
        out.extend(struct.pack(int_fmt, np))
        for _ in range(np):
            process_function()

        # debug: lineinfo (always preserved here; --strip-all uses lua_dump strip=1)
        nline = read_int()
        out.extend(struct.pack(int_fmt, nline))
        out.extend(read_bytes(nline * sz_int))

        # debug: locvars
        nloc = read_int()
        if strip_locvars:
            for _ in range(nloc):
                read_string_raw()
                read_bytes(sz_int * 2)
            out.extend(struct.pack(int_fmt, 0))
        else:
            out.extend(struct.pack(int_fmt, nloc))
            for _ in range(nloc):
                out.extend(read_string_raw())
                out.extend(read_bytes(sz_int * 2))

        # debug: upvalue names
        nupnames = read_int()
        if strip_upvalues:
            for _ in range(nupnames):
                read_string_raw()
            out.extend(struct.pack(int_fmt, 0))
        else:
            out.extend(struct.pack(int_fmt, nupnames))
            for _ in range(nupnames):
                out.extend(read_string_raw())

    process_function()
    if pos != n:
        raise ValueError(f"trailing bytes after Lua 5.3.5 chunk ({n - pos} bytes)")
    return bytes(out)


class XZLuacCompiler:
    """Reusable Lua 5.3.5 bytecode compiler backed by an XZLua native plugin."""

    def __init__(self, plugin: Path | None = None):
        self.plugin = Path(plugin) if plugin is not None else find_default_plugin()
        self._dll = ctypes.CDLL(str(self.plugin))
        self._bind()
        self._L = self._dll.luaL_newstate()
        if not self._L:
            raise RuntimeError("luaL_newstate failed")

    def _bind(self) -> None:
        d = self._dll
        d.luaL_newstate.restype = ctypes.c_void_p
        d.luaL_newstate.argtypes = []
        d.lua_close.restype = None
        d.lua_close.argtypes = [ctypes.c_void_p]
        d.lua_settop.restype = None
        d.lua_settop.argtypes = [ctypes.c_void_p, ctypes.c_int]
        d.lua_tolstring.restype = ctypes.c_char_p
        d.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_size_t)]
        d.luaL_loadbufferx.restype = ctypes.c_int
        d.luaL_loadbufferx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_char_p,
        ]
        d.lua_dump.restype = ctypes.c_int
        d.lua_dump.argtypes = [ctypes.c_void_p, _LUA_WRITER_CB, ctypes.c_void_p, ctypes.c_int]

    def close(self) -> None:
        if getattr(self, "_L", None):
            self._dll.lua_close(self._L)
            self._L = None

    def __enter__(self) -> "XZLuacCompiler":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _last_error(self) -> str:
        ln = ctypes.c_size_t(0)
        msg = self._dll.lua_tolstring(self._L, -1, ctypes.byref(ln))
        return msg.decode("utf-8", errors="replace") if msg else "unknown Lua error"

    def compile_bytes(
        self,
        source: bytes,
        chunk_name: str = "@chunk",
        *,
        strip_locvars: bool = False,
        strip_upvalues: bool = False,
        strip_all: bool = False,
        verify: bool = True,
    ) -> bytes:
        if not self._L:
            raise RuntimeError("compiler is closed")
        source = _strip_bom_and_shebang(source)
        cname = chunk_name.encode("utf-8")
        self._dll.lua_settop(self._L, 0)
        rc = self._dll.luaL_loadbufferx(self._L, source, len(source), cname, b"t")
        if rc != 0:
            err = self._last_error()
            self._dll.lua_settop(self._L, 0)
            raise SyntaxError(f"compile failed ({chunk_name}): {err}")

        buf = bytearray()

        @_LUA_WRITER_CB
        def _writer(_L, p, sz, _ud):
            if sz:
                buf.extend(ctypes.string_at(p, sz))
            return 0

        drc = self._dll.lua_dump(self._L, _writer, None, 1 if strip_all else 0)
        self._dll.lua_settop(self._L, 0)
        if drc != 0:
            raise RuntimeError(f"lua_dump failed ({chunk_name}): status={drc}")

        result = bytes(buf)
        if not strip_all and (strip_locvars or strip_upvalues):
            result = strip_bytecode_debug(
                result,
                strip_locvars=strip_locvars,
                strip_upvalues=strip_upvalues,
            )

        if verify:
            vrc = self._dll.luaL_loadbufferx(self._L, result, len(result), cname, b"b")
            if vrc != 0:
                err = self._last_error()
                self._dll.lua_settop(self._L, 0)
                raise RuntimeError(f"verify load failed ({chunk_name}): {err}")
            self._dll.lua_settop(self._L, 0)

        return result


def compile_source(
    source: bytes | str,
    chunk_name: str = "@chunk",
    *,
    strip_locvars: bool = False,
    strip_upvalues: bool = False,
    strip_all: bool = False,
    plugin: Path | None = None,
    verify: bool = True,
) -> bytes:
    raw = source.encode("utf-8") if isinstance(source, str) else source
    with XZLuacCompiler(plugin=plugin) as compiler:
        return compiler.compile_bytes(
            raw,
            chunk_name=chunk_name,
            strip_locvars=strip_locvars,
            strip_upvalues=strip_upvalues,
            strip_all=strip_all,
            verify=verify,
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="XZLua offline Lua 5.3.5 bytecode compiler (xzluac)")
    ap.add_argument("input", nargs="?", help="Input .lua file path (single-file mode)")
    ap.add_argument("-o", "--output", help="Output .luac file path (single-file mode)")
    ap.add_argument("--src-dir", help="Input directory for batch compilation")
    ap.add_argument("--dst-dir", help="Output directory for batch compilation")
    ap.add_argument("--ext", default=".lua", help="Source extension in batch mode (default: .lua)")
    ap.add_argument("--out-ext", default=".luac", help="Output extension in batch mode (default: .luac)")
    ap.add_argument("--chunk-name", help="Explicit Lua chunk name in single-file mode (default: @<input>)")
    ap.add_argument("--chunk-prefix", default="@", help="Chunk name prefix in batch mode (default: @)")
    ap.add_argument("--strip-locvars", action="store_true", help="Strip local variable debug tables while keeping source and lineinfo")
    ap.add_argument("--strip-upvalues", action="store_true", help="Strip upvalue debug names while keeping source and lineinfo")
    ap.add_argument("-s", "--strip-all", action="store_true", help="Strip all debug information (source, lineinfo, locvars, upvalues)")
    ap.add_argument("--plugin", help="Explicit path to native xlua plugin (.dll / .so / xlua)")
    ap.add_argument("--no-verify", action="store_true", help="Skip roundtrip binary load verification")
    args = ap.parse_args(argv)

    plugin = Path(args.plugin) if args.plugin else None
    verify = not args.no_verify

    if args.src_dir:
        if not args.dst_dir:
            ap.error("--dst-dir is required with --src-dir")
        src_root = Path(args.src_dir)
        dst_root = Path(args.dst_dir)
        if not src_root.exists():
            print(f"xzluac: error: source directory does not exist: {src_root}", file=sys.stderr)
            return 2
        if not src_root.is_dir():
            print(f"xzluac: error: source path is not a directory: {src_root}", file=sys.stderr)
            return 2
        files = sorted(p for p in src_root.rglob(f"*{args.ext}") if p.is_file())
        if not files:
            has_any = any(src_root.iterdir())
            if not has_any:
                print(f"xzluac: warning: source directory is empty ({src_root}); compiled 0 files")
            else:
                print(f"xzluac: warning: no files matched *{args.ext} under {src_root}; compiled 0 files")
            return 0

        # Pre-flight collision check: refuse if ANY output overwrites ANY input source or collides with another output.
        plan: list[tuple[Path, str, Path]] = []
        src_keys: dict[str, Path] = {}
        for src in files:
            rel = src.relative_to(src_root)
            out_path = dst_root / rel.with_suffix(args.out_ext)
            plan.append((src, rel.as_posix(), out_path))
            src_keys[_norm_path_key(src)] = src
        seen_out: dict[str, Path] = {}
        for src, _rel_posix, out_path in plan:
            out_key = _norm_path_key(out_path)
            if out_key in src_keys:
                conflict = src_keys[out_key]
                print(
                    f"xzluac: error: output path would overwrite input source file: {out_path} (conflicts with {conflict})",
                    file=sys.stderr,
                )
                return 2
            if out_key in seen_out:
                print(
                    f"xzluac: error: duplicate output path {out_path} from {seen_out[out_key]} and {src}",
                    file=sys.stderr,
                )
                return 2
            seen_out[out_key] = src

        total_in = 0
        total_out = 0
        with XZLuacCompiler(plugin=plugin) as compiler:
            for src, rel_posix, out_path in plan:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                raw = src.read_bytes()
                compiled = compiler.compile_bytes(
                    raw,
                    chunk_name=f"{args.chunk_prefix}{rel_posix}",
                    strip_locvars=args.strip_locvars,
                    strip_upvalues=args.strip_upvalues,
                    strip_all=args.strip_all,
                    verify=verify,
                )
                out_path.write_bytes(compiled)
                total_in += len(raw)
                total_out += len(compiled)
        ratio = (total_out / total_in * 100.0) if total_in else 0.0
        print(
            f"xzluac: compiled {len(files)} files ({total_in} -> {total_out} bytes, {ratio:.1f}%)"
        )
        return 0

    if not args.input:
        ap.error("Provide an input .lua file or --src-dir/--dst-dir")
    src = Path(args.input)
    if not src.is_file():
        print(f"xzluac: error: input file does not exist: {src}", file=sys.stderr)
        return 2
    out_path = Path(args.output) if args.output else src.with_suffix(".luac")
    if _norm_path_key(src) == _norm_path_key(out_path):
        print(
            f"xzluac: error: output path would overwrite input source file: {out_path}",
            file=sys.stderr,
        )
        return 2
    chunk_name = args.chunk_name or f"@{src.as_posix()}"
    raw = src.read_bytes()
    compiled = compile_source(
        raw,
        chunk_name=chunk_name,
        strip_locvars=args.strip_locvars,
        strip_upvalues=args.strip_upvalues,
        strip_all=args.strip_all,
        plugin=plugin,
        verify=verify,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(compiled)
    print(f"xzluac: {src} -> {out_path} ({len(raw)} -> {len(compiled)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
