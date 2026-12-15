"""收藏原子更新与码表缓存回归，全部文件、网络和发射均隔离。"""
import os as _os
_os.environ.setdefault("CP0_IR_LANG", "zh")  # these tests assert the Chinese source strings
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest import mock

from test_bugfixes import make_bare_app, miir, remote


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.patch(mock.patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'),
                                  XDG_DATA_HOME=str(root / 'data')))
        self.patch(mock.patch.object(miir, 'CACHE_DIR', str(root / 'cache')))
        self.http = self.patch(mock.patch.object(miir.urllib.request, 'urlopen',
                                                side_effect=AssertionError('unexpected network')))
        self.patch(mock.patch.object(miir, 'net_ok', return_value=False))
        self.real_decrypt = miir.decrypt_pattern
        self.patch(mock.patch.object(miir, 'decrypt_pattern', side_effect=self.decrypt))
        for cache in (miir.remote, miir.timing):
            cache.cache_clear()
            self.addCleanup(cache.cache_clear)
        self.app = make_bare_app()
        self.old = dict(mid='tv_1', vendor='mi', label='客厅电视', category='电视', brand='甲')
        self.new = dict(self.old, mid='tv_2', label='新电视')
        self.path = Path(miir._cache_path('code_tv_1_mi'))
        self.good = {'code': 0, 'data': [{'frequency': 38000, 'key': {'power': 'valid'}}]}

    def patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    @staticmethod
    def decrypt(cipher, secret_key=None):
        if cipher not in ('valid', 'updated'):
            raise ValueError('损坏的密文')
        return [9000, 4500, 560]

    def seed(self, payload=None):
        self.path.parent.mkdir(exist_ok=True, parents=True)
        self.path.write_text(json.dumps(payload or self.good), encoding='utf-8')
        old = time.time() - 31 * 86400
        os.utime(self.path, (old, old))

    def respond(self, value):
        self.http.side_effect = None
        response = self.http.return_value.__enter__.return_value
        response.headers = {}
        response.read.return_value = json.dumps(value).encode()

    def test_write_failure_never_promises_success_or_changes_state(self):
        self.app.save_favorite(self.old)
        with mock.patch.object(os, 'replace', side_effect=OSError('磁盘已满')):
            for entry in (dict(mid='tv_3'), dict(self.old, label='new')):
                self.app._request_save_favorite(entry)
                self.assertIn('失败', self.app.toast[0])
                self.assertEqual(self.app.state, remote.load_state())
            self.assertFalse(self.app.delete_favorite('tv_1'))
            self.assertEqual(self.app.state, remote.load_state())
            self.assertEqual(self.app.state['saved'], [self.old])

    def test_rename_failure_keeps_label_and_input(self):
        self.app.save_favorite(self.old)
        self.app.model = {'id': 'tv_1', 'name': self.old['label']}
        self.app._open_rename_item({'kind': 'saved_model', 'label': '电视',
                                    'data': self.app.model}, return_screen='remote')
        self.app._rename_ctx['custom'] = 'bedroom'
        with mock.patch.object(os, 'replace', side_effect=OSError()):
            self.app._rename_key('ENTER')
        self.assertEqual(self.app.state, remote.load_state())
        self.assertEqual(self.app.model['name'], '客厅电视')
        self.assertEqual(self.app._rename_ctx['custom'], 'bedroom')
        self.assertIn('失败', self.app.toast[0])

    def test_failed_replace_then_retry_commits_once(self):
        self.app.save_favorite(dict(self.old, custom_label=True))
        self.app._request_save_favorite(self.new)
        with mock.patch.object(os, 'replace', side_effect=OSError()):
            self.app._save_confirm_key('ENTER')
        self.assertEqual(self.app.state, remote.load_state())
        self.assertEqual(self.app.screen, 'save_confirm')
        self.assertIn('失败', self.app.toast[0])
        with mock.patch.object(remote, 'save_state', wraps=remote.save_state) as save:
            self.app._save_confirm_key('ENTER')
        save.assert_called_once()
        self.assertEqual(self.app.screen, 'remote')
        self.assertEqual(remote.load_state()['saved'], [dict(self.new, custom_label=True,
                                                               label='客厅电视')])

    def test_keep_more_than_24_favorites(self):
        for i in range(30):
            self.app.save_favorite({'mid': str(i)})
        self.assertEqual([s['mid'] for s in remote.load_state()['saved']],
                         [str(i) for i in reversed(range(30))])

    def test_bad_refresh_retains_stale_and_disk_copy(self):
        for response in (None, {'data': []}, {'data': {'key': {}}},
                         {'data': {'key': {'power': 'bad'}}},
                         {'code': -1, 'data': {'key': {'power': 'updated'}}},
                         {'data': {'frequency': -1, 'key': {'power': 'updated'}}},
                         {'data': {'type': 2, 'key': {'1002': 'broken'}}}):
            with self.subTest(response=response):
                miir.remote.cache_clear()
                self.seed()
                before = self.path.read_bytes()
                self.respond(response)
                self.assertEqual(miir.remote('tv_1', 'mi')['keys'], {'power': 'valid'})
                self.assertEqual(self.path.read_bytes(), before)
        miir.remote.cache_clear()
        self.http.side_effect = OSError('offline')
        self.assertEqual(miir.remote('tv_1', 'mi')['keys'], {'power': 'valid'})

    def test_good_refresh_replaces_stale_cache(self):
        self.seed()
        self.respond({'data': {'key': {'power': 'updated'}}})
        self.assertEqual(miir.remote('tv_1', 'mi')['keys'], {'power': 'updated'})
        self.assertEqual(json.loads(self.path.read_text())['data']['key'], {'power': 'updated'})

    def test_offline_copy_survives_restart_and_cache_eviction(self):
        self.seed()
        self.app.save_favorite(self.old)
        self.path.unlink()
        miir.remote.cache_clear()
        self.assertEqual(miir.cached_remote('tv_1')['keys'], {'power': 'valid'})
        self.assertEqual(miir.timing('tv_1', 'power', 'mi'), (38000, [9000, 4500, 560]))
        self.http.assert_not_called()
        self.app.delete_favorite('tv_1')
        self.assertIsNone(miir.cached_remote('tv_1'))

    def test_saved_model_first_open_migrates_old_cache_without_http(self):
        self.seed()
        self.app.state['saved'] = [self.old]
        result = self.app._direct('tv_1', 'mi')
        self.assertEqual(result['names'], ['power'])
        self.path.unlink()
        miir.remote.cache_clear()
        self.assertEqual(miir.timing('tv_1', 'power', 'mi')[0], 38000)
        self.http.assert_not_called()

    def test_failed_state_commit_reverts_new_pin_and_keeps_original(self):
        self.seed()
        self.app.save_favorite(self.old)
        self.path.unlink()
        data = dict(id='tv_2', vendor='mi', keys={'power': 'updated'})
        self.app._request_save_favorite(dict(self.new, _remote=data))
        with mock.patch.object(remote, 'save_state', return_value=False):
            self.app._save_confirm_key('ENTER')
        self.assertEqual(remote.load_state()['saved'], [self.old])
        self.assertEqual(miir.cached_remote('tv_1')['keys'], {'power': 'valid'})
        self.assertIsNone(miir.cached_remote('tv_2'))

    def test_vendor_resolution_prefers_pins_even_if_model_prefix_is_wrong(self):
        self.app.state['saved'] = [dict(self.old, vendor=None)]
        data = dict(id='tv_1', frequency=38000, vendor='kk', keys={'power': 'valid'})
        self.app.save_favorite(dict(self.old, vendor='kk', _remote=data))
        self.assertEqual(miir.remote('tv_1')['vendor'], 'kk')
        self.assertEqual(miir.cached_remote('tv_1'), data)
        self.http.assert_not_called()

    def test_no_power_button_can_have_metadata_before_valid_key(self):
        self.respond({'data': {'key': {'repeat_code': '', 'info': 'metadata', 'ok': 'valid'}}})
        self.assertEqual(miir.remote('tv_1', 'mi')['keys']['ok'], 'valid')

    @unittest.skipUnless(shutil.which("openssl"), "openssl required")
    def test_sample_cipher_and_per_model_key_survive_pinning(self):
        # 用合成脉冲生成的 AES-128-ECB + gzip 样本，密钥含高字节。
        cipher = '2DYn/gpsAdaJud4oiQ7PwxN13wRyCbT3i8XXhF6IBSEAs96vkh4bl0m2hLRJXxLt'
        self.respond({'data': [{'key': {'power': cipher}, 'frequency': 40000,
                                'seceret_key': 'fffe808182838485868788898a8b8c8d'}]})
        with mock.patch.object(miir, 'decrypt_pattern', self.real_decrypt):
            data = miir.remote('tv_1', 'mi')
            self.app.save_favorite(dict(self.old, _remote=data))
            self.path.unlink()
            miir.remote.cache_clear()
            self.http.side_effect = AssertionError('unexpected network')
            self.assertEqual(miir.timing('tv_1', 'power', 'mi'),
                             (40000, [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]))

    def test_state_ac_copy_uses_rules_not_cipher_or_lua(self):
        keys = {'1002': '0410000000', '301': '560,560', '302': '560,1690',
                '1522': 'unexecuted'}
        self.seed({'data': {'type': 2, 'key': keys}})
        with mock.patch.object(remote.kkac, '_run_lua', side_effect=AssertionError('Lua')):
            self.app.save_favorite(dict(self.old, kind='state'))
            self.path.unlink()
            miir.remote.cache_clear()
            self.assertTrue(self.app._direct('tv_1', 'mi')['ac'])
        miir.decrypt_pattern.assert_not_called()
        self.http.assert_not_called()
