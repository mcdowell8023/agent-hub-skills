import contextlib
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dispatch_grants as grants


class PlanGrantsFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / 'wb'
        self.cwd = self.root / 'projects' / 'item'
        self.cwd.mkdir(parents=True)
        self.item = 'RD-IT-123'
        self.scope = 'Synthetic local fixtures only'
        env = patch.dict(os.environ, {'HOME': tmp.name, 'XDG_STATE_HOME': str(self.home / 'state'),
                                       'PASEO_HOME': str(self.home / '.paseo'), 'PASEO_AGENT_ID': ''})
        env.start()
        self.addCleanup(env.stop)
        from dispatch_catalog import Catalog
        self.catalog = Catalog.__new__(Catalog)
        self.catalog.plan_keys = ['step-router', 'step-fast', 'step-deep',
                                  'minimax-fast', 'minimax-deepseek', 'minimax-m4']
        self.catalog.legacy_plan_key = 'step-router'
        # Use only synthetic personal inventory. Real catalog contents are never needed by these tests.
        self.catalog.models = {}
        self.catalog.rank = {}
        self.catalog.providers = {}
        self.catalog.by_id = {}
        self.catalog.by_name = {}
        self.catalog.families = {}
        for n, key in enumerate(self.catalog.plan_keys):
            provider = 'sample-step' if key.startswith('step-') else 'sample-minimax'
            model_id = 'synthetic/' + key + '-v1'
            self.catalog.models[key] = {'provider': provider, 'id': model_id,
                                        'usage': 'personal', 'billing': 'personal'}
            self.catalog.rank[key] = n % 3 + 1
            if provider not in self.catalog.providers:
                self.catalog.providers[provider] = {
                    'billing': 'personal', 'wallet': provider + '-wallet',
                    'planEndpoint': {'upstream': 'synthetic', 'baseUrls': ['https://example.invalid/v1']}}
            self.catalog.by_id[model_id] = key
            self.catalog.by_name[provider, model_id] = key
            self.catalog.families[provider] = provider
        self.catalog.models['ordinary-personal'] = {'provider': 'sample-step', 'id': 'synthetic/ordinary-v1',
                                                       'usage': 'personal'}
        self.catalog.by_id['synthetic/ordinary-v1'] = 'ordinary-personal'
        self.catalog.by_name['sample-step', 'synthetic/ordinary-v1'] = 'ordinary-personal'
        self.catalog.rank['ordinary-personal'] = 1
        self.catalog.models['upstream-model'] = {'provider': 'upstream', 'id': 'paid/model',
                                                  'usage': 'upstream'}
        self.catalog.providers['upstream'] = {'billing': 'upstream'}
        self.catalog.by_id['paid/model'] = 'upstream-model'
        self.catalog.by_name['upstream', 'paid/model'] = 'upstream-model'
        self.catalog.families['upstream'] = 'upstream'
        self.catalog_patch = patch.object(grants, 'CATALOG', self.catalog)
        self.catalog_patch.start()
        self.addCleanup(self.catalog_patch.stop)

    def spec(self, key):
        return self.catalog.spec(key)

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = grants.main(list(args))
        return rc, json.loads(out.getvalue())

    def plan(self, *models, item=None, cwd=None, extra=()):
        args = ['plan-grant', '--cwd', str(cwd or self.cwd), '--scope', self.scope, '--user-approved']
        if item is not False:
            args += ['--work-item', item or self.item]
        for model in models:
            args += ['--model', model]
        return self.cli(*args, *extra)

    def metadata(self, agent='parent', workspace='workspace-1', cwd=None, parent=None):
        root = self.home / '.paseo' / 'agents' / 'workspace-slug'
        root.mkdir(parents=True, exist_ok=True)
        path = root / (agent + '.json')
        path.write_text(json.dumps({
            'id': agent, 'workspaceId': workspace, 'cwd': str(cwd or self.cwd),
            'labels': {'paseo.parent-agent-id': parent} if parent else {}}))
        path.chmod(0o664)

    def show(self, item=None, cwd=None, agent=None):
        args = ['plan-show']
        if item is not False:
            args += ['--work-item', item or self.item]
        if cwd is not None:
            args += ['--cwd', str(cwd)]
        return grants.plan_grant_details(work_item=None if item is False else (item or self.item),
                                         cwd=cwd or (None if item is False else self.cwd),
                                         paseo_agent_id=agent)

    def test_models_is_read_only_and_exposes_short_keys_exact_specs_and_wallets(self):
        rc, rows = self.cli('plan-models')
        self.assertEqual(rc, 0)
        self.assertEqual([row['key'] for row in rows], self.catalog.plan_keys)
        self.assertEqual(rows[0]['spec'], self.spec('step-router'))
        self.assertEqual(rows[0]['wallet'], 'sample-step-wallet')
        self.assertFalse((self.home / 'state').exists())

    def test_grant_order_snapshot_show_and_explicit_whole_order_replacement(self):
        models = ['minimax-deepseek', 'step-fast']
        rc, record = self.plan(*models)
        self.assertEqual(rc, 0)
        self.assertEqual(record['kind'], 'plan-v2')
        self.assertEqual([row['key'] for row in record['models']], models)
        self.assertEqual(self.show()['models'], [self.spec(key) for key in models])
        rc, shown = self.cli('plan-show', '--work-item', self.item, '--cwd', str(self.cwd))
        self.assertEqual(rc, 0)
        self.assertEqual(shown['models'], [self.spec('minimax-deepseek'), self.spec('step-fast')])
        rc, _ = self.plan('step-deep', extra=['--expires-at',
                                              (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()])
        self.assertEqual(rc, 0)
        shown = self.show()
        self.assertEqual(shown['models'], [self.spec('step-deep')])
        paths = list((self.home / 'state' / 'rift-dispatch' / 'step-plan-grants').glob('*.json'))
        self.assertEqual(len(paths), 1)
        self.assertEqual(paths[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(paths[0].parent.stat().st_mode & 0o777, 0o700)

    def test_rejects_empty_unknown_duplicate_wildcard_payg_and_non_plan_short_keys(self):
        bad = [('',), ('unknown',), ('step-router', 'step-router'),
               ('step-router', self.spec('step-router')), ('*',), ('sample-*/model',),
               (self.spec('upstream-model'),), ('step-fast*',)]
        for values in bad:
            with self.subTest(values=values):
                self.assertNotEqual(self.plan(*values)[0], 0)
        self.assertIsNone(self.show())
        # An exact spec is accepted only when it is the canonical catalog spelling.
        self.assertEqual(self.plan(self.spec('step-fast'))[0], 0)

    def test_short_key_remap_directory_growth_and_endpoint_drift_do_not_widen_snapshot(self):
        self.assertEqual(self.plan('step-fast', 'minimax-fast')[0], 0)
        frozen_spec = self.spec('step-fast')
        original = deepcopy(self.catalog.models['step-fast'])
        # Removing authorization keeps the model in the personal catalog, but revokes its eligibility.
        self.catalog.models['step-fast'] = dict(original, id='synthetic/remapped-v2')
        self.catalog.plan_keys.remove('step-fast')
        self.catalog.by_id.pop(original['id'])
        self.catalog.by_id['synthetic/remapped-v2'] = 'step-fast'
        self.catalog.by_name[original['provider'], 'synthetic/remapped-v2'] = 'step-fast'
        self.catalog.models['step-new'] = {'provider': 'sample-step', 'id': 'synthetic/new-v1',
                                           'usage': 'personal'}
        self.catalog.by_id['synthetic/new-v1'] = 'step-new'
        self.catalog.by_name['sample-step', 'synthetic/new-v1'] = 'step-new'
        self.catalog.rank['step-new'] = 1
        self.catalog.plan_keys.append('step-new')
        self.assertEqual(self.show()['models'], [self.spec('minimax-fast')])
        # Restore the exact model; a changed wallet or endpoint invalidates only that frozen row.
        self.catalog.models['step-fast'] = original
        self.catalog.by_id[original['id']] = 'step-fast'
        self.catalog.plan_keys.append('step-fast')
        self.catalog.providers['sample-step']['wallet'] = 'changed-wallet'
        self.assertEqual(self.show()['models'], [self.spec('minimax-fast')])
        self.catalog.providers['sample-step']['wallet'] = 'sample-step-wallet'
        self.catalog.providers['sample-step']['planEndpoint']['baseUrls'].append('https://other.invalid/v1')
        self.assertEqual(self.show()['models'], [self.spec('minimax-fast')])
        self.catalog.providers['sample-step']['planEndpoint']['baseUrls'].pop()
        self.assertEqual(self.plan('step-fast', 'minimax-fast')[0], 0)
        self.assertEqual(self.show()['models'], [frozen_spec, self.spec('minimax-fast')])

    def test_retired_model_is_skipped_without_losing_other_frozen_models(self):
        self.assertEqual(self.plan('step-fast', 'minimax-deepseek')[0], 0)
        del self.catalog.models['step-fast']
        self.assertEqual(self.show()['models'], [self.spec('minimax-deepseek')])

    def test_expiry_revoke_and_invalid_tampering_fail_closed(self):
        until = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        self.assertEqual(self.plan('step-fast', extra=['--expires-at', until])[0], 0)
        with patch.object(grants, '_now', return_value=datetime.fromisoformat(until)):
            self.assertIsNone(self.show())
        self.assertNotEqual(self.plan('step-fast', extra=['--expires-at', '2027-01-01'])[0], 0)
        self.assertEqual(self.plan('step-fast')[0], 0)
        path, = (self.home / 'state' / 'rift-dispatch' / 'step-plan-grants').glob('*.json')
        doc = json.loads(path.read_text())
        doc['models'][0]['spec'] = self.spec('minimax-deepseek')
        path.write_text(json.dumps(doc))
        self.assertIsNone(self.show())
        self.assertEqual(self.cli('plan-revoke', '--work-item', self.item, '--cwd', str(self.cwd))[0], 0)

    def test_exact_work_item_precedes_session_and_invalid_exact_falls_back(self):
        self.metadata()
        with patch.dict(os.environ, {'PASEO_AGENT_ID': 'parent'}):
            self.assertEqual(self.plan('step-fast', item=False, cwd=self.root)[0], 0)
            self.assertEqual(self.show('RD-IT-999')['models'], [self.spec('step-fast')])
            self.assertEqual(self.plan('minimax-fast')[0], 0)
            self.assertEqual(self.show()['models'], [self.spec('minimax-fast')])
            self.assertEqual(self.show()['workspace_id'], 'workspace-1')
            path = grants._step_record_path(self.show())
            doc = json.loads(path.read_text())
            doc['models'][0]['wallet'] = 'forged-wallet'
            path.write_text(json.dumps(doc))
            # An invalid exact record blocks fallback to the broader session grant.
            self.assertIsNone(self.show())
            self.assertEqual(self.cli('plan-revoke', '--work-item', 'RD-IT-999',
                                      '--cwd', str(self.cwd))[0], 0)
            self.assertIsNone(self.show())
            self.assertEqual(self.cli('plan-revoke', '--work-item', self.item,
                                      '--cwd', str(self.cwd))[0], 0)
            self.assertEqual(self.show()['models'], [self.spec('step-fast')])
            self.assertEqual(self.cli('plan-revoke', '--work-item', 'RD-IT-999',
                                      '--cwd', str(self.cwd))[0], 0)
            self.assertIsNotNone(self.show(item=False, cwd=self.root))

    def test_same_workspace_children_inherit_cross_workspace_and_other_agents_do_not(self):
        self.metadata()
        self.metadata(agent='child', parent='parent')
        with patch.dict(os.environ, {'PASEO_AGENT_ID': 'parent'}):
            self.assertEqual(self.plan('step-deep', item=False, cwd=self.root)[0], 0)
        with patch.dict(os.environ, {'PASEO_AGENT_ID': 'child'}):
            self.assertIsNotNone(self.show(item=False, cwd=self.cwd))
            self.metadata(agent='child', parent='parent', workspace='other')
            self.assertIsNone(self.show(item=False, cwd=self.cwd))
        with patch.dict(os.environ, {'PASEO_AGENT_ID': 'unrelated'}):
            self.metadata(agent='unrelated', workspace='workspace-1')
            self.assertIsNone(self.show(item=False, cwd=self.cwd))

    def test_revoke_deletes_expired_or_drifted_exact_record_without_touching_session(self):
        self.metadata()
        with patch.dict(os.environ, {'PASEO_AGENT_ID': 'parent'}):
            self.assertEqual(self.plan('step-fast', item=False, cwd=self.root)[0], 0)
            until = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
            self.assertEqual(self.plan('minimax-fast', extra=['--expires-at', until])[0], 0)
            with patch.object(grants, '_now', return_value=datetime.fromisoformat(until)):
                self.assertIsNone(self.show())
                self.assertEqual(self.cli('plan-revoke', '--work-item', self.item,
                                          '--cwd', str(self.cwd))[0], 0)
                self.assertEqual(len(list((self.home / 'state' / 'rift-dispatch' / 'step-plan-grants').glob('*.json'))), 1)
            # Restoration of time must not resurrect the deleted record.
            self.assertEqual(self.show()['models'], [self.spec('step-fast')])
            self.assertEqual(self.plan('minimax-fast')[0], 0)
            self.catalog.plan_keys.remove('minimax-fast')
            self.assertIsNone(self.show())
            self.assertEqual(self.cli('plan-revoke', '--work-item', self.item,
                                      '--cwd', str(self.cwd))[0], 0)
            self.catalog.plan_keys.append('minimax-fast')
            self.assertEqual(self.show()['models'], [self.spec('step-fast')])

    def test_legal_short_key_punctuation_and_non_plan_personal_model(self):
        self.catalog.plan_keys.append('sample_model.v2-fast')
        self.catalog.models['sample_model.v2-fast'] = {
            'provider': 'sample-step', 'id': 'synthetic/punctuation-v1', 'usage': 'personal'}
        self.catalog.by_id['synthetic/punctuation-v1'] = 'sample_model.v2-fast'
        self.catalog.by_name['sample-step', 'synthetic/punctuation-v1'] = 'sample_model.v2-fast'
        self.catalog.rank['sample_model.v2-fast'] = 1
        self.assertEqual(self.plan('sample_model.v2-fast')[0], 0)
        self.assertEqual(self.show()['models'], [self.spec('sample_model.v2-fast')])
        self.assertNotEqual(self.plan(self.spec('ordinary-personal'))[0], 0)

    def test_revoke_reports_unlink_failure_instead_of_success(self):
        self.assertEqual(self.plan('step-fast')[0], 0)
        with patch.object(Path, 'unlink', side_effect=PermissionError('synthetic denial')):
            rc, result = self.cli('plan-revoke', '--work-item', self.item, '--cwd', str(self.cwd))
        self.assertNotEqual(rc, 0)
        self.assertIn('error', result)
        self.assertIsNotNone(self.show())

    def test_legacy_v1_remains_fixed_and_new_commands_do_not_mutate_it(self):
        self.metadata()
        with patch.dict(os.environ, {'PASEO_AGENT_ID': 'parent'}):
            self.assertEqual(self.cli('step-plan-grant', '--cwd', str(self.root),
                                      '--scope', self.scope, '--user-approved')[0], 0)
            self.catalog.legacy_plan_key = 'minimax-deepseek'
            old = self.show(item=False, cwd=self.root)
            self.assertEqual(old['kind'], 'step-plan-v1')
            self.assertEqual(old['models'], [grants.STEP_PLAN_MODEL])
            self.assertEqual(self.plan('step-fast', item=False, cwd=self.root)[0], 0)
            self.assertEqual(self.show(item=False, cwd=self.root)['kind'], 'plan-v2')
            self.assertEqual(self.plan('step-deep', item=False, cwd=self.root)[0], 0)
            # Old revoke must never delete or widen a v2 grant.
            self.assertEqual(self.cli('step-plan-revoke')[0], 0)
            self.assertEqual(self.show(item=False, cwd=self.root)['models'], [self.spec('step-deep')])
            before = grants._step_record_path(self.show(item=False, cwd=self.root)).read_bytes()
            self.assertNotEqual(self.cli('step-plan-grant', '--cwd', str(self.root),
                                         '--scope', self.scope, '--user-approved')[0], 0)
            self.assertEqual(grants._step_record_path(self.show(item=False, cwd=self.root)).read_bytes(), before)
            # Explicit migration can revoke a legacy v1 record.
            self.assertEqual(self.cli('plan-revoke', '--cwd', str(self.root))[0], 0)
            self.assertIsNone(self.show(item=False, cwd=self.root))
            self.assertEqual(self.cli('step-plan-grant', '--cwd', str(self.root),
                                      '--scope', self.scope, '--user-approved')[0], 0)
            self.assertEqual(self.cli('plan-revoke', '--cwd', str(self.root))[0], 0)
            self.assertIsNone(self.show(item=False, cwd=self.root))


if __name__ == '__main__':
    unittest.main()
