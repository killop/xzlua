"""Read pinned Git blobs without checking out files or changing a worktree."""
import io
import subprocess

def git(source, *args, **kwargs):
    return subprocess.check_output(['git','--no-optional-locks','-c','core.safecrlf=false',
                                    '-C',source,*args], **kwargs)

def blobs(source, commit, names):
    names = list(names)
    request = ''.join(f'{commit}:{name}\n' for name in names).encode()
    data = io.BytesIO(git(source,'cat-file','--batch',input=request))
    for name in names:
        header = data.readline().split()
        if len(header) != 3 or header[1] != b'blob':
            raise ValueError(f'missing Git input: {name}')
        content = data.read(int(header[2]))
        if data.read(1) != b'\n':
            raise ValueError(f'incomplete Git input: {name}')
        yield name, content
