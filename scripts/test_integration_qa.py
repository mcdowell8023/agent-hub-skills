"""Static entry-contract checks for the rift-integration-qa skill.

Only the entry contract is asserted here: supported modes, no retired
dependencies, review requests must not trigger this entry, referenced files
resolve, and the report template keeps an unfilled verdict.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'rift-integration-qa'
SKILL = (ROOT / 'SKILL.md').read_text(encoding='utf-8')
META = re.search(r'^---\s*\n(.*?)\n---\s*\n', SKILL, re.S).group(1)
PROSE = re.sub(r'```[a-z]*\n.*?```', '', SKILL, flags=re.S)

REQUIRED_MODES = {'tdd', 'verify', 'contract', 'regression', 'deploy-check', 'fake-green', 'auto'}
RETIRED_SKILLS = ('test-driven-development', 'ultraqa', 'agent-review-protocol', 'visual-verdict')


def report_template():
    for block in re.findall(r'```[a-z]*\n(.*?)```', SKILL, re.S):
        if 'VERDICT' in block:
            return block
    return ''


class SkillEntryContract(unittest.TestCase):
    def test_modes_cover_the_required_set(self):
        hint = re.search(r'argument-hint:\s*"\[([^\]]+)\]', META).group(1)
        modes = {item.strip() for item in hint.split('|')}
        self.assertTrue(REQUIRED_MODES <= modes, modes)

    def test_no_dependency_on_unavailable_skills(self):
        for name in RETIRED_SKILLS:
            self.assertNotIn(name, SKILL)

    def test_review_request_does_not_trigger_this_entry(self):
        self.assertNotIn('review', META.lower())
        self.assertNotIn('审查', META)

    def test_referenced_files_resolve(self):
        refs = set(re.findall(r'\]\((references/[A-Za-z0-9_.-]+\.md)\)', SKILL))
        self.assertTrue(refs, 'no relative reference link found')
        for ref in refs:
            self.assertTrue((ROOT / ref).is_file(), ref)

    def test_report_template_keeps_verdict_unfilled(self):
        lines = [line for line in report_template().splitlines() if line.strip()]
        self.assertTrue(lines, 'no report template found')
        self.assertRegex(lines[-1].strip(), r'^VERDICT:\s*<(PASS\|FAIL\|BLOCKED)>$')
        for line in lines:
            if line.startswith('VERDICT:'):
                self.assertNotIn('PASS', line.replace('<PASS|FAIL|BLOCKED>', ''))

    def test_report_template_keeps_status_unfilled(self):
        rows = [line for line in report_template().splitlines() if line.startswith('| 1 ')]
        self.assertTrue(rows, 'no status row found')
        self.assertNotIn('PASS', rows[0])
        self.assertIn('<', rows[0])

    def test_report_template_records_scope_environment_and_owner(self):
        template = report_template()
        for field in ('类型', '环境', '验收人'):
            self.assertIn(field, template)

    def test_pass_verdict_rule_is_explained_outside_the_template(self):
        self.assertRegex(PROSE, r'VERDICT: PASS[^\n]*一行|一行[^\n]*VERDICT: PASS')

    def test_empty_or_all_na_checklist_cannot_yield_pass(self):
        section = SKILL.split('## 6. 报告', 1)[-1]
        rules = [line for line in section.splitlines() if 'PASS' in line]
        blocked = [line for line in rules
                   if 'N/A' in line and 'BLOCKED' in line and ('必测项' in line or '清单' in line)]
        self.assertTrue(blocked, rules)


class VisualCriteriaContract(unittest.TestCase):
    """Guard the visual criteria: approved truncation vs unexpected truncation."""

    def setUp(self):
        self.visual = (ROOT / 'references/visual.md').read_text(encoding='utf-8')

    def section(self, number):
        for part in re.split(r'^## ', self.visual, flags=re.M):
            if part.startswith(number):
                return part
        return ''

    def test_fail_criteria_are_qualified_by_approved_design(self):
        section = self.section('3.')
        for word in ('需求', '批准', '允许'):
            self.assertIn(word, section)

    def test_approved_ellipsis_example_passes(self):
        self.assertRegex(self.visual, r'省略号[^\n]*PASS|PASS[^\n]*省略号')

    def test_unexpected_truncation_example_fails(self):
        self.assertRegex(self.visual, r'(截断|裁)[^\n]*(FAIL|失败)')
        self.assertRegex(self.visual, r'(丢失|看不到|不可见)')

    def test_expected_behaviours_stay_out_of_the_defect_list(self):
        section = self.section('2.')
        for word in ('滚动', '禁用', '省略号'):
            self.assertIn(word, section)


if __name__ == '__main__':
    unittest.main()
