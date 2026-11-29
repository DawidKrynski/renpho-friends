import io
import json
import unittest
import urllib.request
from email.message import Message
from unittest.mock import patch
from urllib.response import addinfourl

import renpho


class ApiRedirectTests(unittest.TestCase):
    def request(self, status, session):
        requests = []

        class Transport(urllib.request.HTTPSHandler):
            def https_open(self, request):
                requests.append(request)
                headers = Message()
                if len(requests) == 1 and status != 200:
                    headers['Location'] = 'https://outside.invalid/collect'
                code = status if len(requests) == 1 else 200
                response = addinfourl(io.BytesIO(b'{"code": 0}'), headers, request.full_url, code)
                response.msg = 'test response'
                return response

        build = urllib.request.build_opener
        with patch.object(urllib.request, '_opener', None), \
                patch.object(urllib.request, 'build_opener', side_effect=lambda *handlers: build(urllib.request.ProxyHandler({}), Transport(), *handlers)), \
                patch.object(renpho, 'device_id', return_value='test-device'), \
                patch.object(renpho, 'tz_headers', return_value={}), \
                patch.object(renpho, 'enc_payload', return_value={'encryptData': 'test-body'}), \
                patch('sys.stderr', new_callable=io.StringIO):
            if status == 200:
                self.assertEqual(renpho.api_post('test', {}, session), {'code': 0})
            else:
                with self.assertRaises(SystemExit):
                    renpho.api_post('test', {}, session)
        return requests

    def test_redirects_never_forward_session_or_login_body(self):
        for status in (301, 302, 303, 307, 308):
            for session in (None, {'token': 'test-token', 'userId': 'test-user'}):
                with self.subTest(status=status, authenticated=session is not None):
                    requests = self.request(status, session)
                    self.assertEqual(len(requests), 1)
                    self.assertEqual(requests[0].full_url, renpho.BASE + '/test')

    def test_success_keeps_post_body_and_authentication(self):
        request, = self.request(200, {'token': 'test-token', 'userId': 'test-user'})
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.get_header('Token'), 'test-token')
        self.assertEqual(request.get_header('Userid'), 'test-user')
        self.assertEqual(json.loads(request.data), {'encryptData': 'test-body'})


if __name__ == '__main__':
    unittest.main()
