import unittest
from learning_summary import summarize

class LearningSummaryTests(unittest.TestCase):
    def test_active_libraries_override_stale_flags_without_mutating_state(self):
        state={'entries':[{'kind':'phrase','word':'old phrase','promoted':True},
                          {'kind':'ad_keyword','word':'NEW WORD','promoted':False},
                          {'kind':'name','word':'fixture','promoted':False},
                          {'kind':'bio','word':'pending','promoted':False}]}
        result=summarize(state,{'phrases':['different phrase'], 'keywords':['newword'],
                                'name_keywords':['fixture'], 'bio_keywords':[]})
        self.assertEqual(result['summary']['total'],4)
        self.assertEqual(result['summary']['promoted'],2)
        self.assertEqual(result['summary']['pending'],2)
        self.assertFalse(result['entries'][0]['promoted'])
        self.assertTrue(state['entries'][0]['promoted'])
        self.assertEqual(sum(v['total'] for v in result['summary']['by_kind'].values()),4)

    def test_empty_and_unknown_kinds_are_accounted_for(self):
        self.assertEqual(summarize({'entries':[]},{})['summary']['total'],0)
        result=summarize({'entries':[{'kind':'legacy','word':'x','promoted':True}]},{})
        self.assertEqual(result['summary']['unknown'],1)
        self.assertEqual(result['summary']['pending'],1)
