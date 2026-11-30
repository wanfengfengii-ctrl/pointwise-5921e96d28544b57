"""换气求解器的纯单元测试，不依赖数据库。"""
import unittest

from score.breath.solver import BreathApplication, ScheduleResult, solve


def app(app_id, voice, options, bar='1', first=0, last=3):
    return BreathApplication(app_id, voice, bar, first, last, frozenset(options))


class SolverTest(unittest.TestCase):
    def test_staggers_voices_and_same_voice_beats(self):
        applications = (
            app(1, 'sop', {1, 3}),
            app(2, 'alto', {1, 3}),
            app(3, 'sop', {2, 3}),
        )
        result = solve(applications)
        self.assertIsInstance(result, ScheduleResult)
        placements = result.placements
        # 同拍最多一个声部。
        self.assertEqual(len(set(placements.values())), len(placements))
        # 同声部两条申请各占不同拍。
        sop_beats = {placements[1], placements[3]}
        self.assertEqual(len(sop_beats), 2)

    def test_no_feasible_window_reports_conflict(self):
        applications = (
            app(1, 'sop', {3}),
            app(2, 'alto', {3}),
        )
        result = solve(applications)
        self.assertNotIsInstance(result, ScheduleResult)
        self.assertEqual({a.app_id for a in result.applications}, {1, 2})

    def test_fixed_placement_is_respected(self):
        applications = (
            app(1, 'sop', {1, 3}),
            app(2, 'alto', {1, 3}),
        )
        result = solve(applications, fixed={1: 1})
        self.assertEqual(result.placements[1], 1)
        self.assertNotEqual(result.placements[2], 1)

    def test_fixed_placement_outside_new_window_conflicts(self):
        applications = (
            app(1, 'sop', {3}),
        )
        result = solve(applications, fixed={1: 1})
        self.assertNotIsInstance(result, ScheduleResult)
        self.assertEqual(result.applications[0].app_id, 1)

    def test_empty_option_application_is_conflict(self):
        applications = (app(1, 'sop', set()), app(2, 'alto', {0}))
        result = solve(applications)
        self.assertNotIsInstance(result, ScheduleResult)
        self.assertEqual(result.applications[0].app_id, 1)


if __name__ == '__main__':
    unittest.main()
