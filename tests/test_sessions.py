import threading
import unittest
from unittest.mock import Mock, patch

from kompas import ComWorker, Kompas, SessionLock


class SessionLockTests(unittest.TestCase):
    def test_second_holder_times_out_without_running(self):
        held, release = threading.Event(), threading.Event()

        def owner():
            with SessionLock(5):
                held.set(); release.wait(5)
        t = threading.Thread(target=owner); t.start()
        try:
            held.wait(5)
            with self.assertRaisesRegex(TimeoutError, 'Another MCP session'):
                with SessionLock(0.2):
                    self.fail('body must not run while another holder owns the lock')
        finally:
            release.set(); t.join()
        with SessionLock(1) as abandoned:  # free again after the owner released it
            self.assertFalse(abandoned)

    def test_dead_owner_is_reported_as_abandoned(self):
        lock = SessionLock(1)
        t = threading.Thread(target=lambda: lock.__enter__()); t.start(); t.join()  # exits while owning
        with SessionLock(1) as abandoned:
            self.assertTrue(abandoned)
        lock.close()


class InstanceNoticeTests(unittest.TestCase):
    def test_started_instance_is_flagged(self):
        k = Kompas()
        with patch('win32com.client.GetActiveObject', side_effect=OSError('not running')), \
             patch('win32com.client.dynamic.Dispatch', return_value=Mock()), \
             patch('win32com.client.gencache.EnsureDispatch', return_value=Mock()):
            k.connect()
        self.assertIn('NEW instance', k._instance_notice)

    def test_running_instance_is_not_flagged_and_stays_late_bound(self):
        k = Kompas(); typed = Mock()
        with patch('win32com.client.GetActiveObject', return_value=typed), \
             patch('win32com.client.dynamic.Dispatch', return_value=Mock()) as late, \
             patch('win32com.client.gencache.EnsureDispatch', return_value=Mock()):
            k.connect()
        late.assert_called_once_with(typed._oleobj_)  # a cached typed wrapper is rewrapped late-bound
        self.assertFalse(getattr(k, '_instance_notice', None))

    def test_notice_reaches_exactly_one_result(self):
        w = ComWorker()
        try:
            backend = Mock(); backend._editing_sketch = None; backend.app7 = None
            backend.status.return_value = {'success': True}
            backend._instance_notice = 'started'
            w.backend = backend
            self.assertEqual(w.call('status')['instance_notice'], 'started')
            backend.status.return_value = {'success': True}
            self.assertNotIn('instance_notice', w.call('status'))
        finally:
            w.backend = None; w.close()


class LateBindingTests(unittest.TestCase):
    def test_only_api5_typelib_is_forgotten(self):
        from win32com import client
        from win32com.client import gencache
        from kompas import keep_api5_late_bound, API5_TYPELIB
        api5, api7 = '{11111111-0000-0000-0000-000000000005}', '{11111111-0000-0000-0000-000000000007}'
        typed = type('ksPart', (), {'__module__': 'win32com.gen_py.' + API5_TYPELIB[1:-1] + 'x0x1x0'})
        other = type('IPart7', (), {'__module__': 'win32com.gen_py.69AC2981-37C0-4379-84FD-5DD2F3C0A520x0x1x0'})
        with patch.dict(gencache.clsidToTypelib, {api5: (API5_TYPELIB, 0, 1, 0), api7: ('{69AC2981}', 0, 1, 0)}), \
             patch.dict(client.CLSIDToClass.mapCLSIDToClass, {api5: typed, api7: other}):
            keep_api5_late_bound()
            self.assertNotIn(api5, gencache.clsidToTypelib); self.assertIn(api7, gencache.clsidToTypelib)
            self.assertNotIn(api5, client.CLSIDToClass.mapCLSIDToClass)
            self.assertIn(api7, client.CLSIDToClass.mapCLSIDToClass)


class InterferenceTests(unittest.TestCase):
    def test_max_pairs_validated_before_com(self):
        k = Kompas(); k._assembly7 = Mock()
        with self.assertRaises(ValueError): k.check_interference(max_pairs=0)
        k._assembly7.assert_not_called()


if __name__ == '__main__':
    unittest.main()
