import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import dispatch_grants as grants


class GrantsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cwd = self.home / 'wb' / 'projects' / 'item'
        self.cwd.mkdir(parents=True)
        env = patch.dict(os.environ, {'HOME': tmp.name, 'XDG_STATE_HOME': str(self.home / 'state')})
        env.start()
        self.addCleanup(env.stop)
        self.item = 'RD-IT-123'
        self.scope = 'Synthetic test fixtures and source in this worktree only'

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = grants.main(list(args))
        return rc, json.loads(out.getvalue())

    def grant(self, item=None, cwd=None, wallet='minimax-code', extra=()):
        return self.cli('grant', '--work-item', item or self.item, '--cwd', str(cwd or self.cwd),
                        '--wallet', wallet, '--scope', self.scope, '--user-approved', *extra)

    def test_exact_work_item_directory_wallet_and_scope(self):
        self.assertIsNone(grants.permitted_wallets(self.item, self.cwd))
        self.assertEqual(self.grant(extra=['--wallet', 'pi/stepfun'])[0], 0)
        self.assertEqual(grants.permitted_wallets(self.item, self.cwd), {'pi/stepfun', 'minimax-code'})
        rc, record = self.cli('show', '--work-item', self.item, '--cwd', str(self.cwd))
        self.assertEqual(rc, 0)
        self.assertEqual(record['scope'], self.scope)
        self.assertIsNone(grants.permitted_wallets('RD-IT-124', self.cwd))
        self.assertIsNone(grants.permitted_wallets(self.item, self.cwd.parent))

    def test_scope_can_use_canonical_alias_but_cannot_escape_wb(self):
        alias = self.cwd.parent / 'alias'
        alias.symlink_to(self.cwd, target_is_directory=True)
        self.assertEqual(self.grant(cwd=alias)[0], 0)
        self.assertEqual(grants.permitted_wallets(self.item, self.cwd), {'minimax-code'})
        external = self.home / 'private'
        external.mkdir()
        escape = self.cwd.parent / 'escape'
        escape.symlink_to(external, target_is_directory=True)
        self.assertNotEqual(self.grant(cwd=escape)[0], 0)
        self.assertIsNone(grants.permitted_wallets(self.item, escape))
        self.assertNotEqual(self.grant(cwd=self.cwd / 'missing')[0], 0)

    def test_need_approval_and_scope_and_item_and_only_named_wallets(self):
        base = ['grant', '--work-item', self.item, '--cwd', str(self.cwd), '--scope', self.scope]
        with contextlib.redirect_stderr(io.StringIO()):
            for args in [base + ['--wallet', 'minimax-code'],
                         base + ['--wallet', 'unknown', '--user-approved']]:
                with self.assertRaises(SystemExit):
                    self.cli(*args)
        self.assertNotEqual(self.grant(item='../*')[0], 0)
        self.assertNotEqual(self.grant(extra=['--scope', ' '])[0], 0)
        self.assertIsNone(grants.permitted_wallets(self.item, self.cwd))

    def test_new_personal_wallet_comes_from_the_catalog_and_needs_its_own_grant(self):
        from dispatch_catalog import CATALOG
        with patch.dict(CATALOG.providers, {'sample': {'billing': 'personal', 'wallet': 'test-wallet'}}):
            self.assertIsNone(grants.permitted_wallets(self.item, self.cwd))
            self.assertEqual(self.grant(wallet='test-wallet')[0], 0)
            self.assertEqual(grants.permitted_wallets(self.item, self.cwd), {'test-wallet'})
        self.assertIsNone(grants.permitted_wallets(self.item, self.cwd))

    def test_expiry_or_close_invalidates_grant(self):
        until = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        self.assertEqual(self.grant(extra=['--expires-at', until])[0], 0)
        with patch.object(grants, '_now', return_value=datetime.fromisoformat(until)):
            self.assertIsNone(grants.permitted_wallets(self.item, self.cwd))
        self.assertNotEqual(self.grant(extra=['--expires-at', '2027-01-01'])[0], 0)
        for _ in range(2):
            self.assertEqual(self.cli('revoke', '--work-item', self.item, '--cwd', str(self.cwd))[0], 0)
        self.assertIsNone(grants.permitted_wallets(self.item, self.cwd))

    def test_copy_to_another_host_does_not_inherit_permission(self):
        from types import SimpleNamespace
        self.assertEqual(self.grant()[0], 0)
        with patch.object(os, 'uname', return_value=SimpleNamespace(nodename='different-device')):
            self.assertIsNone(grants.permitted_wallets(self.item, self.cwd))

    def test_corruption_or_public_permissions_fail_closed(self):
        self.assertEqual(self.grant()[0], 0)
        path, = (self.home / 'state').rglob('*.json')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        path.chmod(0o644)
        self.assertIsNone(grants.permitted_wallets(self.item, self.cwd))
        path.chmod(0o600)
        path.write_text('{"wallets":["minimax-code"]}')
        self.assertIsNone(grants.permitted_wallets(self.item, self.cwd))

    def test_independent_atomic_records_under_concurrent_writes(self):
        docs = [grants.make_grant('RD-IT-' + str(i), self.cwd, ['minimax-code'], self.scope, None)
                for i in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(grants.save_grant, docs * 2))
        for doc in docs:
            self.assertEqual(grants.permitted_wallets(doc['work_item'], self.cwd), {'minimax-code'})


class CodexExhaustionTest(unittest.TestCase):
    def setUp(self):
        self.account = {'type': 'chatgpt', 'email': 'unit@example.invalid', 'planType': 'pro', 'workspaceName': 'test'}
        self.now = datetime.now(timezone.utc)
        self.reset = int((self.now + timedelta(hours=2)).timestamp())
        self.bucket = {'limitId': 'codex', 'planType': 'pro', 'rateLimitReachedType': 'rate_limit_reached',
                       'primary': {'usedPercent': 100, 'resetsAt': self.reset},
                       'credits': {'hasCredits': False, 'unlimited': False}, 'secondary': None}

    def check(self, bucket=None, account=None, after=None, limits=None):
        snapshot = self.bucket if bucket is None else bucket
        live = self.account if account is None else account
        if limits is None:
            limits = {'rateLimitsByLimitId': {'codex': snapshot}, 'rateLimits': snapshot}
        with patch.object(grants, '_codex_snapshot', return_value=(live, limits, live if after is None else after)):
            return grants.codex_exhaustion()

    def test_requires_current_account_confirmed_default_codex_bucket_and_future_reset(self):
        self.assertEqual(self.check()['reset_at'], datetime.fromtimestamp(self.reset, timezone.utc).isoformat())
        for field, value in [('rateLimitReachedType', None), ('rateLimitReachedType', '429'),
                             ('limitId', 'codex_other'), ('planType', 'business'),
                             ('primary', {'usedPercent': 80, 'resetsAt': self.reset}),
                             ('primary', {'usedPercent': 100, 'resetsAt': 1}),
                             ('credits', {'hasCredits': True}), ('rateLimitReachedType', 'workspace_owner_credits_depleted')]:
            with self.subTest(field=field, value=value):
                self.assertIsNone(self.check(dict(self.bucket, **{field: value})))
        self.assertIsNone(self.check(after=dict(self.account, workspaceName='different')))
        self.assertIsNone(self.check(account={'type': 'apiKey'}))
        self.assertIsNone(self.check(limits={'rateLimitsByLimitId': {'review': self.bucket}, 'rateLimits': self.bucket}))

    def test_switch_and_early_recovery_do_not_reuse_evidence(self):
        self.assertIsNotNone(self.check())
        self.assertIsNone(self.check(bucket=dict(self.bucket, rateLimitReachedType=None)))
        with patch.object(grants, '_codex_snapshot', side_effect=TimeoutError):
            self.assertIsNone(grants.codex_exhaustion())

    def test_last_blocking_window_must_also_reset(self):
        both = dict(self.bucket, secondary={'usedPercent': 100, 'resetsAt': self.reset + 86400})
        recovered = datetime.fromisoformat(self.check(both)['reset_at'])
        self.assertEqual(int(recovered.timestamp()), self.reset + 86400)
        unknown = dict(self.bucket, secondary={'usedPercent': 100, 'resetsAt': None})
        self.assertIsNone(self.check(unknown))


if __name__ == '__main__':
    unittest.main()
