"""Manage local, work-item-specific WB permissions and inspect current Codex limits."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time

from dispatch_catalog import CATALOG


LIMIT_TYPES = frozenset(('rate_limit_reached', 'workspace_member_usage_limit_reached',
                         'workspace_owner_usage_limit_reached'))


def _wallets():
    return {p['wallet'] for p in CATALOG.providers.values() if p['billing'] == 'personal'}


def _now():
    return datetime.now(timezone.utc)


def _target(work_item, cwd, require_exists=True):
    if (not isinstance(work_item, str) or len(work_item) > 128 or not work_item[-1:].isdigit()
            or not re.fullmatch(r'[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*', work_item)):
        raise ValueError('Expected a concrete work-item ID such as RD-IT-123.')
    root = (Path.home() / 'wb').resolve(strict=require_exists)
    path = Path(cwd).expanduser().resolve(strict=require_exists)
    if (require_exists and not path.is_dir()) or not path.is_relative_to(root):
        raise ValueError('Expected a directory inside the local WB workspace.')
    return str(path)


def _expiry(value):
    if value is None:
        return None
    instant = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if instant.tzinfo is None or instant <= _now():
        raise ValueError('Expiry must be a future timestamp with time zone.')
    return instant.astimezone(timezone.utc).isoformat()


def make_grant(work_item, cwd, wallets, scope, expires_at):
    target = _target(work_item, cwd)
    if not isinstance(wallets, (list, tuple)) or not wallets or not set(wallets) <= _wallets():
        raise ValueError('Expected one or more supported wallets.')
    if not isinstance(scope, str) or not scope.strip() or len(scope) > 1024 or not scope.isprintable():
        raise ValueError('Describe the approved development, test or acceptance data scope in one line.')
    return {'work_item': work_item, 'cwd': target, 'wallets': sorted(set(wallets)),
            'scope': scope.strip(), 'expires_at': _expiry(expires_at)}


def _record_path(work_item, target, create=False):
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    directory = state / 'rift-dispatch' / 'work-item-grants'
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('The local grant directory must be private and owned by the current user.')
    binding = [os.uname().nodename, os.getuid(), work_item, target]
    key = hashlib.sha256(json.dumps(binding).encode()).hexdigest()
    return directory / (key + '.json')


def save_grant(record):
    path = _record_path(record['work_item'], record['cwd'], create=True)
    # Each permission has its own file. Readers see either the old or the whole new record.
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as tmp:
        try:
            json.dump(record, tmp, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def grant_details(work_item, cwd):
    """Return an unexpired permission for this exact work item and canonical task directory."""
    try:
        target = _target(work_item, cwd)
        path = _record_path(work_item, target)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > 16384):
                return None
            record = json.load(handle)
        if record['work_item'] == work_item and record['cwd'] == target:
            return make_grant(work_item, target, record['wallets'], record['scope'], record['expires_at'])
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        pass
    return None


def permitted_wallets(work_item, cwd):
    record = grant_details(work_item, cwd)
    return set(record['wallets']) if record else None


STEP_PLAN_MODEL = 'pi/stepfun/step-router-v1'


def _scope(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 1024 or not value.isprintable():
        raise ValueError('Describe the approved scope in one line.')
    return value.strip()


def _paseo_metadata(agent_id):
    if not isinstance(agent_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', agent_id):
        raise ValueError('Invalid local Paseo agent ID.')
    root = Path(os.environ.get('PASEO_HOME') or Path.home() / '.paseo') / 'agents'
    matches = list(root.glob('*/' + agent_id + '.json')) + list(root.glob(agent_id + '.json'))
    matches = [path for path in matches if not path.is_symlink()]
    if len(matches) != 1:
        raise ValueError('Expected exactly one local Paseo metadata file.')
    path = matches[0]
    current = path
    while True:
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('Paseo metadata path must be local and owned by the current user.')
        if current == root.parent:
            break
        current = current.parent
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o002 or info.st_size > 4 * 1024 * 1024):
            raise ValueError('Invalid Paseo metadata file.')
        row = json.load(handle)
    if not isinstance(row, dict) or row.get('id', agent_id) != agent_id:
        raise ValueError('Paseo metadata identity mismatch.')
    workspace = row.get('workspaceId')
    directory = row.get('cwd') or row.get('workspacePath')
    if not isinstance(workspace, str) or not workspace or len(workspace) > 256:
        raise ValueError('Paseo metadata has no workspace ID.')
    if not isinstance(directory, str):
        raise ValueError('Paseo metadata has no workspace directory.')
    labels = row.get('labels') if isinstance(row.get('labels'), dict) else {}
    return {'id': agent_id, 'workspaceId': workspace,
            'cwd': str(Path(directory).expanduser().resolve(strict=True)),
            'parent': labels.get('paseo.parent-agent-id')}


def _paseo_chain(agent_id):
    chain = []
    seen = set()
    while agent_id:
        if agent_id in seen or len(chain) >= 16:
            raise ValueError('Invalid Paseo parent chain.')
        seen.add(agent_id)
        row = _paseo_metadata(agent_id)
        chain.append(row)
        agent_id = row.get('parent')
    if len({row['workspaceId'] for row in chain}) != 1:
        raise ValueError('Paseo parent chain crosses workspaces.')
    return chain


def make_step_grant(work_item, cwd, scope, expires_at, paseo_agent_id=None):
    """Create a separate Step Plan permission; never infer it from wallet grants or emergency mode."""
    root = (Path.home() / 'wb').resolve(strict=True)
    target = Path(cwd).expanduser().resolve(strict=True)
    if not target.is_dir() or not target.is_relative_to(root):
        raise ValueError('Expected a directory inside the local WB workspace.')
    record = {'kind': 'step-plan-v1', 'model': STEP_PLAN_MODEL, 'work_item': work_item,
              'cwd': str(target), 'scope': _scope(scope), 'expires_at': _expiry(expires_at)}
    if work_item is not None:
        _target(work_item, target)
        if target != root:
            record['cwd'] = str(target)
        agent_id = os.environ.get('PASEO_AGENT_ID')
        if agent_id:
            chain = _paseo_chain(agent_id)
            if not all(Path(row['cwd']).is_relative_to(root) for row in chain):
                raise ValueError('The Paseo workspace is outside WB.')
            record.update(paseo_agent_id=chain[-1]['id'], workspace_id=chain[0]['workspaceId'],
                          workspace_cwd=chain[-1]['cwd'])
    else:
        if target != root:
            raise ValueError('A Paseo Step Plan grant must be bound to the WB root.')
        chain = _paseo_chain(paseo_agent_id or os.environ.get('PASEO_AGENT_ID'))
        if not all(Path(row['cwd']).is_relative_to(root) for row in chain):
            raise ValueError('The Paseo workspace is outside WB.')
        record.update(paseo_agent_id=chain[-1]['id'], workspace_id=chain[0]['workspaceId'],
                      workspace_cwd=chain[-1]['cwd'])
    return record


def _step_record_path(record, create=False):
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    directory = state / 'rift-dispatch' / 'step-plan-grants'
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('The Step Plan grant directory must be private and owned by the current user.')
    binding = [os.uname().nodename, os.getuid(), record.get('paseo_agent_id'),
               record.get('work_item'), record['cwd']]
    key = hashlib.sha256(json.dumps(binding).encode()).hexdigest()
    return directory / (key + '.json')


def save_step_grant(record):
    if record.get('kind') != 'step-plan-v1' or record.get('model') != STEP_PLAN_MODEL:
        raise ValueError('Invalid Step Plan grant.')
    path = _step_record_path(record, create=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as tmp:
        try:
            json.dump(record, tmp, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _step_records():
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    directory = state / 'rift-dispatch' / 'step-plan-grants'
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('The Step Plan grant directory must be private and owned by the current user.')
    for path in directory.glob('*.json'):
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as handle:
                info = os.fstat(handle.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_mode & 0o077 or info.st_size > 16384):
                    continue
                record = json.load(handle)
        except (OSError, ValueError):
            continue
        try:
            bound = isinstance(record, dict) and _step_record_path(record) == path
        except (KeyError, TypeError, ValueError):
            bound = False
        if bound:
            yield path, record


def step_grant_details(paseo_agent_id=None, work_item=None, cwd=None):
    """Read one exact, unexpired Step Plan grant, including same-workspace children."""
    try:
        root = (Path.home() / 'wb').resolve(strict=True)
        agent_id = paseo_agent_id or os.environ.get('PASEO_AGENT_ID')
        chain = _paseo_chain(agent_id) if agent_id else []
        ancestors = {row['id'] for row in chain}
        if work_item is not None:
            target = _target(work_item, cwd)
        else:
            target = Path(cwd).expanduser().resolve(strict=True) if cwd else root
            if not target.is_relative_to(root) or not chain:
                return None
        records = sorted(_step_records(), key=lambda item: item[1].get('work_item') is None)
        for path, record in records:
            if record.get('kind') != 'step-plan-v1' or record.get('model') != STEP_PLAN_MODEL:
                continue
            if work_item is not None:
                if record.get('work_item') == work_item and record.get('cwd') == target:
                    pass
                elif record.get('work_item') is None and record.get('cwd') == str(root):
                    pass
                else:
                    continue
            else:
                if record.get('work_item') is not None or record.get('cwd') != str(root):
                    continue
            if record.get('paseo_agent_id'):
                if (record['paseo_agent_id'] not in ancestors
                        or record.get('workspace_id') != chain[0]['workspaceId']):
                    continue
            elif chain:
                continue
            try:
                _expiry(record.get('expires_at'))
                _scope(record.get('scope'))
            except ValueError:
                continue
            return record
    except (AttributeError, KeyError, OSError, RuntimeError, StopIteration, TypeError, ValueError):
        return None


def revoke_step_grant(paseo_agent_id=None, work_item=None, cwd=None, exact=False):
    record = step_grant_details(paseo_agent_id, work_item, cwd)
    if record is not None and (not exact or record.get('work_item') == work_item):
        for path, candidate in _step_records():
            if candidate == record:
                path.unlink()
                break
    return {'revoked': True}


def _codex_snapshot():
    """Ask one local official app-server for the active account, its current limits, then the account again."""
    command = ['codex', '-c', 'chatgpt_base_url="https://chatgpt.com/backend-api"',
               'app-server', '--listen', 'stdio://']
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + 12
    buffered = b''
    with process, selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)

        def send(message):
            process.stdin.write((json.dumps(message) + '\n').encode())
            process.stdin.flush()

        def request(number, method, params=None):
            nonlocal buffered
            message = {'id': number, 'method': method}
            if params is not None:
                message['params'] = params
            send(message)
            while time.monotonic() < deadline:
                if b'\n' not in buffered:
                    if not selector.select(max(0, deadline - time.monotonic())):
                        break
                    chunk = os.read(process.stdout.fileno(), 65536)
                    if not chunk or len(buffered) > 1024 * 1024:
                        break
                    buffered += chunk
                    continue
                raw, buffered = buffered.split(b'\n', 1)
                reply = json.loads(raw)
                if reply.get('method') == 'account/updated':
                    raise ValueError('Codex account changed during the query.')
                if reply.get('id') == number:
                    return reply['result']
            raise TimeoutError('Codex account status unavailable.')

        try:
            request(1, 'initialize', {'clientInfo': {'name': 'rift_dispatch_quota', 'version': '1'}})
            send({'method': 'initialized'})
            first = request(2, 'account/read', {'refreshToken': False})['account']
            if not isinstance(first, dict) or first.get('type') != 'chatgpt':
                return None, None, None
            limits = request(3, 'account/rateLimits/read')
            last = request(4, 'account/read', {'refreshToken': False})['account']
            return first, limits, last
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def codex_exhaustion():
    """Return live default-bucket exhaustion evidence or None. Never persist account or quota responses."""
    try:
        first, limits, last = _codex_snapshot()
        if (not isinstance(first, dict) or first != last or first.get('type') != 'chatgpt'
                or not first.get('email') or not first.get('planType') or first['planType'] == 'unknown'):
            return None
        buckets = limits.get('rateLimitsByLimitId')
        bucket = limits['rateLimits'] if buckets is None else buckets['codex']
        if (bucket.get('limitId') != 'codex' or bucket.get('rateLimitReachedType') not in LIMIT_TYPES
                or bucket.get('planType') not in (None, first['planType'])):
            return None
        credits = bucket.get('credits') or {}
        if credits.get('hasCredits') or credits.get('unlimited'):
            return None
        resets = []
        now = _now().timestamp()
        for name in ('primary', 'secondary'):
            window = bucket.get(name)
            if window is None:
                continue
            usage = window['usedPercent']
            if type(usage) not in (int, float) or not 0 <= usage <= 100:
                return None
            if usage == 100:
                reset = window['resetsAt']
                if type(reset) is not int or reset <= now:
                    return None
                resets.append(reset)
        if resets:
            return {'source': 'codex.account/rateLimits/read',
                    'reset_at': datetime.fromtimestamp(max(resets), timezone.utc).isoformat()}
    except (AttributeError, KeyError, OSError, OverflowError, TypeError, ValueError, subprocess.SubprocessError):
        pass
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='action', required=True)
    grant = sub.add_parser('grant', help='Record explicit user approval until closeout or optional earlier expiry.')
    show = sub.add_parser('show', help='Read the approved data scope and wallets for an exact work item and cwd.')
    revoke = sub.add_parser('revoke', help='Revoke this directory grant when the work item closes.')
    sub.add_parser('quota', help='Read current local Codex account limits without starting a model turn.')
    step = sub.add_parser('step-plan-grant', help='Record explicit Step Plan approval for one local agent or work item.')
    step_revoke = sub.add_parser('step-plan-revoke', help='Revoke one Step Plan permission.')
    step.add_argument('--work-item', help='Exact work item; omit only for a local Paseo agent grant.')
    step.add_argument('--cwd', required=True, help='WB root for a Paseo grant, exact task directory otherwise.')
    step.add_argument('--scope', required=True, help='User-approved scope. Exclude secrets.')
    step.add_argument('--expires-at', help='Optional earlier expiry, ISO 8601 with time zone.')
    step.add_argument('--user-approved', action='store_true', required=True)
    step_revoke.add_argument('--work-item')
    step_revoke.add_argument('--cwd')
    for cmd in (grant, show, revoke):
        cmd.add_argument('--work-item', required=True)
        cmd.add_argument('--cwd', required=True, help='Exact WB task directory.')
    grant.add_argument('--wallet', action='append', required=True, choices=sorted(_wallets()))
    grant.add_argument('--scope', required=True, help='User-approved scope of work and data. Exclude secrets.')
    grant.add_argument('--expires-at', help='Optional earlier expiry, ISO 8601 with time zone.')
    grant.add_argument('--user-approved', action='store_true', required=True,
                       help='Use only after the user explicitly authorizes this item, directory, scope and wallets.')
    args = ap.parse_args(argv)
    try:
        if args.action == 'quota':
            result = codex_exhaustion()
        elif args.action == 'step-plan-grant':
            result = make_step_grant(args.work_item, args.cwd, args.scope, args.expires_at)
            save_step_grant(result)
        elif args.action == 'step-plan-revoke':
            result = revoke_step_grant(work_item=args.work_item, cwd=args.cwd,
                                        exact=args.work_item is not None)
        elif args.action == 'show':
            result = grant_details(args.work_item, args.cwd)
        elif args.action == 'revoke':
            target = _target(args.work_item, args.cwd, require_exists=False)
            try:
                _record_path(args.work_item, target).unlink(missing_ok=True)
            except FileNotFoundError:
                pass
            result = {'revoked': True}
        else:
            result = make_grant(args.work_item, args.cwd, args.wallet, args.scope, args.expires_at)
            save_grant(result)
    except (OSError, RuntimeError, TypeError, ValueError):
        print(json.dumps({'error': 'Invalid work item, WB directory, scope, expiry, or private storage.'}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
