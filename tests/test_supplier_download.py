import socket
import unittest
from unittest.mock import patch

from app import download_feed


class SupplierDownloadTests(unittest.TestCase):
    @patch('http.client.HTTPSConnection')
    @patch('socket.getaddrinfo')
    def test_unicode_url_preserves_existing_query_encoding(self, resolve, connection):
        resolve.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'<yml_catalog/>'
        self.assertEqual(
            download_feed('https://example.org/прайс.yml?name=К&key=a%2Fb+1'),
            b'<yml_catalog/>',
        )
        self.assertEqual(
            connection.return_value.request.call_args.args,
            ('GET', '/%D0%BF%D1%80%D0%B0%D0%B9%D1%81.yml?name=%D0%9A&key=a%2Fb+1'),
        )
