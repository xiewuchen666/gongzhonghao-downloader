import json
import tempfile
import unittest
from unittest.mock import Mock
from account_history import AccountArchive, identify_account
from platform_history import PlatformHistoryClient, PlatformDenied, WrongAccount, parse_platform_page

ACCOUNT=dict(identify_account('https://mp.weixin.qq.com/s?__biz=MzExample%3D%3D'),name='测试公众号')
URL='https://mp.weixin.qq.com/s?__biz=MzExample%3D%3D&mid=8&idx=1'

def payload(total=1):
    info={'appmsgex':[{'title':'短文字','link':URL,'create_time':1792197371}, {'title':'次条','link':URL.replace('idx=1','idx=2'),'create_time':1792197371}]}
    return {'base_resp':{'ret':0},'publish_page':json.dumps({'total_count':total,'publish_list':[{'publish_info':json.dumps(info)}]})}

class PlatformTests(unittest.TestCase):
    def test_nested_publication_groups_keep_secondary_posts(self):
        records,count,total,has_more=parse_platform_page(payload(),ACCOUNT)
        self.assertEqual(len(records),2)
        self.assertEqual(count,1)
        self.assertEqual(total,1)
        self.assertIsNone(has_more)

    def test_rejects_another_accounts_articles(self):
        other=json.loads(json.dumps(payload()).replace('MzExample','MzOther'))
        with self.assertRaises(WrongAccount): parse_platform_page(other,ACCOUNT)

    def test_login_scopes_cookies_to_official_host(self):
        client=PlatformHistoryClient.from_login({'token':'123','cookies':[{'name':'slave_sid','value':'PRIVATE','domain':'mp.weixin.qq.com'},{'name':'other','value':'NO','domain':'evil.example'}]})
        self.addCleanup(client.session.close)
        self.assertFalse(client.session.trust_env)
        self.assertEqual([c.name for c in client.session.cookies],['slave_sid'])

    def test_login_requires_auth_cookie(self):
        with self.assertRaises(Exception): PlatformHistoryClient.from_login({'token':'123','cookies':[]})

    def test_frequency_control_stops_immediately(self):
        session=Mock()
        session.get.return_value.status_code=200
        session.get.return_value.json.return_value={'base_resp':{'ret':200013,'err_msg':'freq control'}}
        client=PlatformHistoryClient(session,'PRIVATE_TOKEN')
        with self.assertRaises(PlatformDenied) as error: client.request('appmsgpublish',{})
        self.assertIn('200013',str(error.exception))
        self.assertNotIn('PRIVATE_TOKEN',str(error.exception))
        self.assertEqual(session.get.call_count,1)
        self.assertFalse(session.get.call_args.kwargs['allow_redirects'])

    def test_search_matches_public_identifier_not_only_name(self):
        client=PlatformHistoryClient(Mock(),'123')
        client.request=Mock(return_value={'list':[{'nickname':'测试公众号','fakeid':'MzOther=='}]})
        with self.assertRaises(WrongAccount): client.verify_target(ACCOUNT)

    def test_collect_requires_explicit_terminal_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            archive=AccountArchive(directory,ACCOUNT)
            client=PlatformHistoryClient(Mock(),'123')
            client.verify_target=Mock(return_value=ACCOUNT['biz'])
            client.request=Mock(return_value=payload())
            client.collect(archive)
            self.assertTrue(archive.data['history_complete'])
            self.assertEqual(len(archive.data['items']),2)

    def test_error_keeps_archive_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            archive=AccountArchive(directory,ACCOUNT)
            client=PlatformHistoryClient(Mock(),'123')
            client.verify_target=Mock(return_value=ACCOUNT['biz'])
            client.request=Mock(side_effect=PlatformDenied('200013'))
            with self.assertRaises(PlatformDenied): client.collect(archive)
            self.assertFalse(archive.data['history_complete'])
            self.assertEqual(archive.data['items'],[])

if __name__=='__main__': unittest.main()
