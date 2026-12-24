import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scorpion_shadow import git, replay, velocity


class Shadow(unittest.TestCase):
    def test_velocity(self):
        self.assertIsNone(velocity([1]*15))
        self.assertEqual(velocity([0]*8+[8000000]*8)['ms_per_revision'],1)

    def test_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            git(root,'init','-q')
            for i in range(65):
                path = root/'odd name'
                if i%3==2:
                    path.unlink()
                else:
                    path.write_text(str(i))
                git(root,'add','-A')
                git(root,'-c','user.name=test','-c','user.email=test@example.invalid',
                    'commit','-qm',str(i))
            result = replay(root,'HEAD','test',1)
            self.assertEqual(result['valid_pairs'],64)
            self.assertEqual(len(result['epochs']),1)
            with patch('scorpion_shadow.incremental',return_value={}):
                result = replay(root,'HEAD','test',1)
            self.assertGreater(result['repairs'],0)
            self.assertIsNone(result['velocity'])

class Trends(unittest.TestCase):
    def test_daily(self):
        from scorpion_trend import trend
        rows = [dict(day='2026-12-0'+str(i),metrics={'ms':2*i}) for i in (1,1,2,4)]
        self.assertIsNone(trend(rows[:3])['per_day'])
        self.assertEqual(trend(rows)['per_day']['ms'],2)

    def test_incomplete(self):
        from scorpion_trend import read_metric
        with self.assertRaises(ValueError):
            read_metric(lambda name:dict(failed=1))
