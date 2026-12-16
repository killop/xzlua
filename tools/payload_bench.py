"""Compare inline POD with a ZLua pool handle on exactly the same xLua userdata."""
import argparse
import os
from pathlib import Path
import subprocess

import native
import upstream
from workdirs import work_directory


def run(folder, plugin):
    out=work_directory(folder)
    out.mkdir(parents=True,exist_ok=False)
    upstream.verify_zlua()
    src=upstream.UPSTREAM_ZLUA/'ZLua~/zlua-runtime/marshal'
    # No managed pointers in this experiment. Supply just the three private
    # IL2CPP hooks instead of linking a second VM or altering the pool source.
    (out/'gc').mkdir()
    (out/'il2cpp-config.h').write_text('#include <cassert>\n#define IL2CPP_ASSERT assert\n')
    (out/'il2cpp-object-internals.h').touch()
    (out/'gc/GarbageCollector.h').write_text('''#include <cstdlib>
namespace il2cpp::gc {
struct GarbageCollector {
    static void* AllocateFixed(size_t n, void*) { return std::malloc(n); }
    static void FreeFixed(void* p) { std::free(p); }
    static void SetWriteBarrier(void**,size_t) {}
};
}
''')
    native.setup_compiler()
    env=dict(os.environ,TMP=str(out),TEMP=str(out),TMPDIR=str(out))
    subprocess.run(['cl.exe','/nologo','/std:c++17','/O2','/MD','/EHsc','/utf-8','/I',out,'/I',src,
                    Path(__file__).with_name('PayloadBench.cpp').resolve(),src/'ByValPayloadPool.cpp',
                    '/Fe:pool.exe'],cwd=out,check=True,env=env)
    rows=subprocess.check_output([out/'pool.exe',plugin.resolve()],cwd=out,env=env,timeout=90)
    (out/'payload.csv').write_bytes(rows)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--plugin',type=Path,required=True)
    args=parser.parse_args()
    run(args.work,args.plugin)
