"""换气排期的端到端规则测试。

例谱定稿（小节 1，四拍）的拍格：
- 高声部 sop：拍 0 唱 A B，拍 1 休止，拍 2 唱 C，拍 3 休止；
- 低声部 alto：拍 0 休止，拍 1 唱 D，拍 2 休止，拍 3 休止。
因此 sop 可换气拍为 {1, 3}，alto 可换气拍为 {0, 2, 3}。
"""
from contextlib import closing

from score.breath import service, store
from score.edition.readback import read_edition
from score.web.app import connect_score
from score.web.navigation import preview_url
from tests.support import ScoreCase


def publish_bar_one(case) -> int:
    revision = case.site.work().number
    status, preview = case.browser.get(preview_url(revision, '1', '1'))
    assert status == 200
    form = preview.forms['publish-form']
    status, edition = case.browser.post(form.action, form.hidden)
    assert status == 201
    return int(edition.nodes['edition']['data-number'])


class BreathSchedulingTest(ScoreCase):
    def setUp(self):
        super().setUp()
        self.edition = publish_bar_one(self)

    def db(self):
        return closing(connect_score(self.site.db))

    def desk(self):
        with self.db() as db:
            return service.desk_view(db, self.edition)

    def apply(self, voice, bar='1', first=0, last=3):
        with self.db() as db:
            return service.add_application(db, self.edition, voice, bar, first, last)

    def placements_by_voice(self):
        desk = self.desk()
        self.assertIsNotNone(desk.active_plan)
        return {item.voice: item.beat for item in desk.active_plan.placements}

    def test_application_rests_only_and_staggers_beats(self):
        self.apply('sop')
        self.assertEqual(self.placements_by_voice(), {'sop': 1})
        self.apply('alto')
        placed = self.placements_by_voice()
        self.assertEqual(len(set(placed.values())), 2, '同一拍安排了两个声部')
        self.assertNotEqual(placed['alto'], 1, '低声部被排到了唱词拍 1')
        self.assertIn(placed['alto'], (0, 2, 3))

    def test_window_without_rest_is_rejected(self):
        # 高声部拍 0 有唱词，窗 [0,0] 内没有休止拍。
        with self.assertRaises(service.BreathRuleError):
            self.apply('sop', first=0, last=0)
        with self.db() as db:
            self.assertEqual(store.list_applications(db, self.edition), ())
            self.assertIsNone(store.get_active_plan(db, self.edition))

    def test_reschedule_moves_changeable_beats_and_keeps_history(self):
        sop = self.apply('sop')                          # 落在拍 1
        self.apply('alto', first=2, last=3)             # 可选 2、3
        with self.db() as db:
            service.change_window(db, self.edition, sop, 3, 3, mode='reissue')
        placed = self.placements_by_voice()
        self.assertEqual(placed['sop'], 3, '高声部换气窗临时缩到只剩第四拍')
        self.assertNotEqual(placed['alto'], 3, '低声部没有为高声部让出第四拍')
        plans = self.desk().plans
        old_plan = next(plan for plan in plans if plan.status == store.PLAN_SUPERSEDED)
        with self.db() as db:
            old_view = service.plan_history_view(db, self.edition, old_plan.plan_id)
        self.assertEqual(old_view.plan.status, store.PLAN_SUPERSEDED)

    def test_conflict_round_reports_apps_and_keeps_old_table(self):
        self.apply('sop', first=3, last=3)
        alto = self.apply('alto', first=2, last=3)
        active_before = self.desk().active_plan.plan.plan_id
        with self.db() as db:
            with self.assertRaises(service.BreathRuleError) as caught:
                service.change_window(db, self.edition, alto, 3, 3, mode='reissue')
        message = str(caught.exception)
        self.assertIn('原换气表继续生效', message)
        self.assertIn(str(alto), message)
        self.assertIn('第 4 至 4 拍', message)
        # 拍窗修改随事务回滚，原表仍是生效表。
        self.assertEqual(self.desk().active_plan.plan.plan_id, active_before)
        with self.db() as db:
            row = store.get_application(db, alto)
            self.assertEqual((row.first_beat, row.last_beat), (2, 3))
            rejected = [p for p in store.list_plans(db, self.edition)
                        if p.status == store.PLAN_REJECTED]
        self.assertTrue(rejected, '被拒绝的轮次没有留痕')

    def test_pickup_protected_blocks_conflicting_change(self):
        sop = self.apply('sop')
        self.apply('alto')
        with self.db() as db:
            service.pickup_table(db, self.edition, 'sop', protected=True)
            with self.assertRaises(service.BreathRuleError):
                service.change_window(db, self.edition, sop, 3, 3, mode='protect')
        self.assertEqual(self.placements_by_voice()['sop'], 1)

    def test_pickup_reissue_invalidates_old_table(self):
        sop = self.apply('sop')
        self.apply('alto')
        with self.db() as db:
            pickup = service.pickup_table(db, self.edition, 'alto', protected=False)
            old_plan_id = pickup.plan.plan_id
            service.change_window(db, self.edition, sop, 3, 3, mode='reissue')
            pickups = store.list_pickups(db, self.edition, 'alto')
            new_plan = store.get_active_plan(db, self.edition)
        self.assertEqual(len(pickups), 1)
        self.assertFalse(pickups[0].active)
        self.assertEqual(pickups[0].superseded_by_plan, new_plan.plan_id)
        with self.db() as db:
            old_view = service.plan_history_view(db, self.edition, old_plan_id)
        self.assertEqual(old_view.plan.status, store.PLAN_SUPERSEDED)

    def test_started_bar_is_locked(self):
        sop = self.apply('sop')
        self.apply('alto')
        with self.db() as db:
            service.mark_bar_started(db, self.edition, '1')
            with self.assertRaises(service.BreathRuleError):
                service.add_application(db, self.edition, 'alto', '1', 0, 0)
            with self.assertRaises(service.BreathRuleError):
                service.change_window(db, self.edition, sop, 3, 3, mode='reissue')
        self.assertIn('1', self.desk().started_bars)
        self.assertEqual(self.placements_by_voice()['sop'], 1)

    def test_working_score_changes_do_not_touch_frozen_options(self):
        old = self.worksheet()
        self.submit(old, 'insert', 3, draft='Z')
        with self.db() as db:
            frozen = read_edition(db, self.edition).snapshot
        self.assertEqual(service.eligible_beats_for(frozen, 'sop', '1'), (1, 3))

    def test_pickup_requires_existing_plan_and_known_voice(self):
        with self.db() as db:
            with self.assertRaises(service.BreathRuleError):
                service.pickup_table(db, self.edition, 'sop', protected=False)
        self.apply('sop')
        with self.db() as db:
            with self.assertRaises(service.BreathRuleError):
                service.pickup_table(db, self.edition, 'tenor', protected=False)

    def test_unknown_edition_and_application_are_404(self):
        status, page = self.browser.get('/breath?edition=999')
        self.assertEqual(status, 404)
        self.apply('sop')
        status, page = self.browser.post('/breath/window', {
            'edition': str(self.edition), 'app_id': '999',
            'first_beat': '3', 'last_beat': '3', 'mode': 'protect',
        })
        self.assertEqual(status, 404)

    def test_same_voice_requests_occupy_distinct_beats(self):
        # 高声部两条申请：一条窗 [1,1] 锁拍 1，另一条全窗只能去拍 3。
        self.apply('sop', first=1, last=1)
        self.apply('sop', first=0, last=3)
        beats = [item.beat for item in self.desk().active_plan.placements]
        self.assertEqual(sorted(beats), [1, 3])

    def test_invalid_form_returns_400(self):
        status, page = self.browser.post('/breath/apply', {
            'edition': str(self.edition), 'voice': 'sop', 'bar': '1',
            'first_beat': '0', 'last_beat': '0',
        })
        self.assertEqual(status, 400)
        status, page = self.browser.post('/breath/window', {
            'edition': str(self.edition), 'app_id': '1',
            'first_beat': '3', 'last_beat': '3', 'mode': 'sideways',
        })
        self.assertEqual(status, 400)
        status, page = self.browser.post('/breath/start', {
            'edition': str(self.edition), 'bar': '999',
        })
        self.assertEqual(status, 400)

    def test_desk_page_exposes_rules_and_history_links(self):
        self.apply('sop')
        status, page = self.browser.get(f'/breath?edition={self.edition}')
        self.assertEqual(status, 200)
        self.assertIn('breath-rules', page.nodes)
        self.assertIn('apply-form', page.forms)
        self.assertIn('plan-history', page.nodes)
