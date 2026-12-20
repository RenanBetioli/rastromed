"""Independent sandbox probe; run only inside tools/check.sh."""
import errno
import os
import resource
import socket

for directory in ('/', '/dev', '/dev/shm', '/usr', '/etc', '/proc'):
    try:
        fd = os.open(directory + '/rm-probe', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError as exc:
        assert exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM, errno.ENOENT), (directory, exc)
    else:
        os.close(fd)
        raise AssertionError('write unexpectedly succeeded: ' + directory)

root = os.getcwd()
# bwrap only creates the empty parent directories needed for the project mount.
home = os.path.dirname(os.path.dirname(root))
home_parent = os.path.dirname(home)
assert os.listdir(home_parent) == [os.path.basename(home)], os.listdir(home_parent)
assert os.listdir(home) == [os.path.basename(os.path.dirname(root))], os.listdir(home)
assert not os.path.exists(os.path.join(home, '.bashrc')), 'host home is visible'
assert not os.path.exists(os.path.join(home, '.profile')), 'host home is visible'
try:
    with open(os.path.join(root, 'rastromed', 'service.py'), 'a'):
        pass
except OSError as exc:
    assert exc.errno == errno.EROFS, exc
else:
    raise AssertionError('source tree is writable')
with open(os.path.join(root, '.local', 'scratch-ok'), 'w') as stream:
    stream.write('scratch')

assert resource.getrlimit(resource.RLIMIT_CPU) == (120, 120), resource.getrlimit(resource.RLIMIT_CPU)
assert resource.getrlimit(resource.RLIMIT_AS) == (1073741824, 1073741824)
assert resource.getrlimit(resource.RLIMIT_FSIZE) == (16777216, 16777216)
assert resource.getrlimit(resource.RLIMIT_NPROC) == (2048, 2048)
expected_env = {'PATH', 'HOME', 'TMPDIR', 'LC_ALL', 'PYTHONPATH', 'PYTHONDONTWRITEBYTECODE',
                'RASTROMED_SANDBOX', 'PWD'}
assert set(os.environ) == expected_env, set(os.environ)
assert os.environ['HOME'].startswith(root)
assert os.environ['TMPDIR'].startswith(root)

with open('/proc/net/dev') as stream:
    assert [line.split(':')[0].strip() for line in stream if ':' in line] == ['lo']
with socket.socket() as sock:
    sock.settimeout(1)
    assert sock.connect_ex(('192.0.2.1', 443)) == errno.ENETUNREACH
try:
    socket.getaddrinfo('example.com', 443)
except OSError:
    pass
else:
    raise AssertionError('DNS resolution unexpectedly succeeded')

# Several files avoid the per-file limit while checking the mount-wide quota.
try:
    for index in range(40):
        with open(os.path.join(os.environ['TMPDIR'], 'quota-%d' % index), 'wb') as stream:
            stream.write(b'x' * 1800000)
except OSError as exc:
    assert exc.errno == errno.ENOSPC, exc
else:
    raise AssertionError('tmpfs quota was not enforced')

print('sandbox probe: mounts ro, no host home, env clean, rlimits, no network, tmpfs ENOSPC OK')
